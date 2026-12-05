// @vitest-environment jsdom
import { describe, expect, it } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { AgentText } from './AgentText'
import { parseControls, parseWave } from './widgetView'

const SOURCE = `
amplitude_slider = widgets.FloatSlider(
    value=1.0,
    min=0.0,
    max=3.0,
    step=0.1,
    description="Amplitude A:",
)
frequency_slider = widgets.FloatSlider(
    value=1.0, min=0.5, max=4.0, step=0.1, description="Frequency B:",
)
phase_slider = widgets.FloatSlider(
    value=0.0, min=-2 * np.pi, max=2 * np.pi, step=0.1, description="Phase shift C:",
)
function_toggle = widgets.ToggleButtons(
    options=["sine", "cosine"], value="sine", description="Function:",
)

def plot_trig(amplitude, frequency, phase, func):
    if func == "sine":
        y = amplitude * np.sin(frequency * x + phase)
    else:
        y = amplitude * np.cos(frequency * x + phase)

widgets.interactive_output(plot_trig, {"amplitude": amplitude_slider, "frequency": frequency_slider, "phase": phase_slider, "func": function_toggle})
`

describe('coordinator visuals', () => {
  it('reads slider and toggle controls and the sine wave they drive', () => {
    const controls = parseControls(SOURCE)
    expect(controls.map(control => control.description)).toEqual(['Amplitude A:', 'Frequency B:', 'Phase shift C:', 'Function:'])
    expect(controls[2]).toMatchObject({ min: -2 * Math.PI, max: 2 * Math.PI })
    expect(parseWave(SOURCE, controls)).toEqual({
      amplitude: 'amplitude_slider', frequency: 'frequency_slider', phase: 'phase_slider', shape: 'function_toggle',
    })
  })

  it('renders coordinator markdown and the cell figure', () => {
    const png = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=='
    const html = renderToStaticMarkup(<AgentText author="coding_agent" source={SOURCE} content={'**What I changed:** a live plot.'} outputs={[
      { output_type: 'display_data', data: { 'image/png': png } },
      { output_type: 'display_data', data: { 'text/plain': 'VBox(...)', 'application/vnd.jupyter.widget-view+json': { model_id: 'abc' } } },
    ]} />)
    expect(html).toContain('<strong>What I changed:</strong>')
    expect(html).not.toContain('**What I changed:**')
    expect(html).toContain('data:image/png;base64,')
    expect(html).toContain('Amplitude A:')
    expect(html).toContain('widget-wave')
    expect(html).not.toContain('Executable JavaScript/widgets are disabled.')
  })
})
