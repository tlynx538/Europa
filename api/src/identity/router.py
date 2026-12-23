import asyncio
import os
from typing import Annotated

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from identity.access import people_roots
from identity.store import SESSION_SECONDS, IdentityError, clean_username

router = APIRouter(prefix='/auth')
COOKIE = 'europa_session'
WRONG = 'That username or password is wrong'
OperationId = Annotated[str, Field(min_length=1, max_length=128, pattern=r'^[A-Za-z0-9_-]+$')]


class Credentials(BaseModel):
    model_config = ConfigDict(extra='forbid')
    username: str = Field(min_length=1, max_length=200)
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
    return {'id': profile['id'], 'username': profile['username'], 'onboarded': profile['onboarded_at'] is not None}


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
    # `onboarded` is false only for a signed-in account that has not finished or skipped first-run setup.
    if value is None:
        return {'needs_setup': False, 'authenticated': True, 'username': None, 'required': False, 'onboarded': True}
    profile = getattr(request.state, 'profile', None)
    return {'needs_setup': await asyncio.to_thread(value.identity.needs_setup), 'authenticated': profile is not None,
            'username': profile['username'] if profile else None, 'required': True,
            'onboarded': profile is None or profile['onboarded_at'] is not None}


@router.post('/signup', status_code=201)
async def signup(request: Request, body: Credentials):
    bundles = profiles(request)
    identity = bundles.identity
    state = request.app.state
    first_roots = (state.notebook_root, state.application_root, state.workspace.root_path)
    later_roots = people_roots(state.application_root)
    current = request.cookies.get(COOKIE)

    def work():
        profile = identity.create_profile(clean_username(body.username), identity.hash_password(body.password),
                                          lambda profile_id, first: first_roots if first else later_roots(profile_id))
        if not bundles.is_default(profile):
            os.makedirs(os.path.dirname(profile['application_root']), mode=0o700, exist_ok=True)
            for key in ('application_root', 'notebook_root', 'workspace_root'):
                os.makedirs(profile[key], mode=0o700, exist_ok=True)
        token = identity.create_session(profile['id'])
        identity.delete_session(current)
        return profile, token
    profile, token = await asyncio.to_thread(work)
    response = JSONResponse(status_code=201, content=public(profile))
    set_cookie(response, token)
    return response


@router.post('/login', status_code=204)
async def login(request: Request, body: Credentials):
    identity = profiles(request).identity

    def work():
        profile = identity.verify(body.username, body.password)
        return profile and identity.create_session(profile['id'])
    token = await asyncio.to_thread(work)
    if not token:
        return JSONResponse(status_code=401, content={'detail': WRONG})
    response = Response(status_code=204)
    set_cookie(response, token)
    return response


@router.post('/logout', status_code=204)
async def logout(request: Request, body: Operation):
    await asyncio.to_thread(profiles(request).identity.delete_session, request.cookies.get(COOKIE))
    response = Response(status_code=204)
    clear_cookie(response)
    return response


@router.get('/me')
async def me(request: Request):
    profiles(request)
    return public(signed_in(request))


@router.post('/onboarded', status_code=204)
async def onboarded(request: Request):
    """First-run setup finished or skipped for the signed-in account. Idempotent; no body."""
    identity = profiles(request).identity
    await asyncio.to_thread(identity.mark_onboarded, signed_in(request)['id'])
    return Response(status_code=204)


@router.post('/switch', status_code=204)
async def switch(request: Request, body: OperationCredentials):
    identity = profiles(request).identity
    signed_in(request)
    current = request.cookies.get(COOKIE)

    def work():
        profile = identity.verify(body.username, body.password)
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
