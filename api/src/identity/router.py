"""Local profile sign-in. Cookies are HttpOnly, SameSite=Strict and loopback-only (no Secure)."""
import asyncio
import os
from typing import Annotated

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from identity.access import bundle, people_roots
from identity.store import SESSION_SECONDS, IdentityError

router = APIRouter(prefix='/auth')
COOKIE = 'europa_session'
WRONG = 'That name or password is wrong'
OperationId = Annotated[str, Field(min_length=1, max_length=128, pattern=r'^[A-Za-z0-9_-]+$')]


class Credentials(BaseModel):
    model_config = ConfigDict(extra='forbid')
    display_name: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=1, max_length=200)


class Operation(BaseModel):
    model_config = ConfigDict(extra='forbid')
    operation_id: OperationId


class OperationCredentials(Credentials):
    operation_id: OperationId


def profiles(request):
    value = getattr(request.app.state, 'profiles', None)
    if value is None:
        raise IdentityError('Profiles are turned off for this server', 404)
    return value


def public(profile):
    return {key: profile[key] for key in ('id', 'display_name', 'slug')}


def signed_in(request):
    profile = getattr(request.state, 'profile', None)
    if profile is None:
        raise IdentityError('Sign in required', 401)
    return profile


def set_cookie(response, token):
    response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, path='/', httponly=True, samesite='strict')


def clear_cookie(response):
    response.set_cookie(COOKIE, '', max_age=0, path='/', httponly=True, samesite='strict')


@router.get('/status')
async def status(request: Request):
    value = getattr(request.app.state, 'profiles', None)
    if value is None:
        return {'needs_setup': False, 'authenticated': True, 'display_name': None, 'required': False}
    profile = getattr(request.state, 'profile', None)
    return {'needs_setup': await asyncio.to_thread(value.identity.needs_setup), 'authenticated': profile is not None,
            'display_name': profile['display_name'] if profile else None, 'required': True}


@router.post('/setup', status_code=201)
async def setup(request: Request, body: Credentials):
    identity = profiles(request).identity
    state = request.app.state
    first = (state.notebook_root, state.application_root, state.workspace.root_path)

    def work():
        hashed = identity.hash_password(body.password)
        profile = identity.create_profile(body.display_name, hashed, lambda _: first, first=True)
        return profile, identity.create_session(profile['id'])
    profile, token = await asyncio.to_thread(work)
    response = JSONResponse(status_code=201, content=public(profile))
    set_cookie(response, token)
    return response


@router.post('/login', status_code=204)
async def login(request: Request, body: Credentials):
    identity = profiles(request).identity

    def work():
        profile = identity.verify(body.display_name, body.password)
        return profile and identity.create_session(profile['id'])
    token = await asyncio.to_thread(work)
    if not token:
        return JSONResponse(status_code=401, content={'detail': WRONG})
    response = Response(status_code=204)
    set_cookie(response, token)
    return response


@router.post('/logout', status_code=204)
async def logout(request: Request, body: Operation):
    # Deletes the presented session even when this is a replay.
    await asyncio.to_thread(profiles(request).identity.delete_session, request.cookies.get(COOKIE))
    response = Response(status_code=204)
    clear_cookie(response)
    return response


@router.get('/me')
async def me(request: Request):
    profiles(request)
    return public(signed_in(request))


@router.post('/profiles', status_code=201)
async def create_profile(request: Request, body: OperationCredentials):
    """New account for another person. The current session stays signed in."""
    identity = profiles(request).identity
    signed_in(request)
    application = bundle(request).application
    roots = people_roots(request.app.state.application_root)

    def create(name, hashed):
        profile = identity.create_profile(name, hashed, roots)
        os.makedirs(os.path.dirname(profile['application_root']), mode=0o700, exist_ok=True)
        for key in ('application_root', 'notebook_root', 'workspace_root'):
            os.makedirs(profile[key], mode=0o700, exist_ok=True)
        return public(profile)

    def work():
        hashed = identity.hash_password(body.password)
        name = body.display_name.strip()
        return application._mutate(body.operation_id, 'identity.profile_create', {'display_name': name},
                                   lambda: create(name, hashed))
    return await asyncio.to_thread(work)


@router.post('/switch', status_code=204)
async def switch(request: Request, body: OperationCredentials):
    """Replace this session with one for another profile. A replay re-checks the password."""
    identity = profiles(request).identity
    signed_in(request)
    current = request.cookies.get(COOKIE)

    def work():
        profile = identity.verify(body.display_name, body.password)
        if not profile:
            return None
        token = identity.create_session(profile['id'])
        identity.delete_session(current)
        return token
    token = await asyncio.to_thread(work)
    if not token:
        return JSONResponse(status_code=401, content={'detail': WRONG})
    response = Response(status_code=204)
    set_cookie(response, token)
    return response
