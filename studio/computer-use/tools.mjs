/**
 * Computer Use tool definitions. Every assistant and helper gets these, so the descriptions are the whole manual a model needs.
 */

const S = (properties = {}, required = []) => ({ type: 'object', properties, ...(required.length ? { required } : {}), additionalProperties: false });
const str = description => ({ type: 'string', description });
const num = description => ({ type: 'number', ...(description ? { description } : {}) });
const WINDOW = str('Window title, application name or id. Default: the window you are working in.');
const NAMED_WINDOW = str('Window title, application name or id.');
/** Positions belong to a picture; the engine finds the place on the screen, whatever the display, scale or window position. */
const POINT = {
  observationId: str('The picture x and y refer to. Default: the last picture you got.'),
  coordinateSpace: { type: 'string', enum: ['image', 'logical', 'physical'], description: 'Default image: pixels in the picture.' },
};
const MAX_WIDTH = { type: 'integer', minimum: 320, maximum: 3840 };
const tool = (name, readOnlyHint, description, parameters = S()) => ({ name, description, annotations: { readOnlyHint }, parameters });
const see = (...args) => tool(args[0], true, ...args.slice(1));
const act = (...args) => tool(args[0], false, ...args.slice(1));
const RESULT = 'Returns a picture of the result and says what changed.';

export const COMPUTER_USE_TOOLS = [
  act('cu_launch_app', `Open an application on this computer by its name ("Files", "Text Editor", "Unity Hub") or as a program with arguments. Waits for its window. ${RESULT}`, S({ command: str('Application name or program.'), args: { type: 'array', items: { type: 'string' } }, cwd: str('Working folder.') }, ['command'])),
  see('cu_capture_window', 'See an application window: returns a picture of it. The best view for working in one application. Works for windows that are covered or on another workspace.', S({ window: WINDOW, maxWidth: MAX_WIDTH })),
  see('cu_capture_screen', 'See a whole display: returns a picture of it.', S({ display: str('Display id. Default: the one in use.'), maxWidth: MAX_WIDTH })),
  see('cu_capture_region', 'See part of the last picture in full detail, for small text. x, y, width and height are pixels in that picture. The result is a new picture with its own positions.', S({ x: num(), y: num(), width: num(), height: num(), ...POINT, maxWidth: MAX_WIDTH }, ['x', 'y', 'width', 'height'])),
  act('cu_left_click', `Click at x, y in the last picture. ${RESULT}`, S({ x: num(), y: num(), ...POINT }, ['x', 'y'])),
  act('cu_double_click', `Double-click at x, y in the last picture. ${RESULT}`, S({ x: num(), y: num(), ...POINT }, ['x', 'y'])),
  act('cu_right_click', `Right-click at x, y in the last picture. ${RESULT}`, S({ x: num(), y: num(), ...POINT }, ['x', 'y'])),
  act('cu_move_mouse', `Move the pointer to x, y in the last picture without clicking, for example to see a tooltip. ${RESULT}`, S({ x: num(), y: num(), ...POINT }, ['x', 'y'])),
  act('cu_drag_drop', `Hold the left button at x1, y1, move to x2, y2 and release. ${RESULT}`, S({ x1: num(), y1: num(), x2: num(), y2: num(), ...POINT }, ['x1', 'y1', 'x2', 'y2'])),
  act('cu_scroll', `Scroll. dy is wheel notches: positive is down, negative is up. dx scrolls right or left. ${RESULT}`, S({ dy: num(), dx: num(), x: num('Where to scroll. Default: the middle of the window.'), y: num(), ...POINT })),
  act('cu_type_text', `Type text where the text cursor is. Click a field first. ${RESULT}`, S({ text: { type: 'string' }, window: WINDOW }, ['text'])),
  act('cu_press_keys', `Press a key or shortcut, or several separated by spaces: "ctrl+s", "enter", "alt+f4", "tab tab enter". ${RESULT}`, S({ keys: { type: 'string' }, window: WINDOW }, ['keys'])),
  see('cu_wait', 'Wait until some text is visible, or without text until the screen changes. Use it for builds, loading and downloads instead of taking pictures again and again. Returns a picture.', S({ text: str('Text to wait for.'), window: WINDOW, seconds: { type: 'number', minimum: 1, maximum: 35 } })),
  see('cu_inspect_accessibility', 'List the buttons, fields and other controls an application describes, with an id and name for cu_press_control. Not every application does.', S({ window: WINDOW })),
  act('cu_press_control', `Press a control from cu_inspect_accessibility. More exact than a click. ${RESULT}`, S({ id: { type: 'string' }, name: { type: 'string' }, window: WINDOW }, ['id', 'name'])),
  see('cu_read_visible_text', 'Read the text in a window, display or earlier picture with OCR on this computer. For models that cannot see pictures, or to copy text.', S({ window: WINDOW, observationId: str('Read what this picture shows, as it is now.'), display: { type: 'string' } })),
  see('cu_list_windows', 'List the open windows: id, title, application, position, workspace.'),
  see('cu_list_displays', 'List the displays: size, position, scale.'),
  see('cu_inspect_active_window', 'Tell which window has the focus.'),
  act('cu_focus_window', `Bring a window to the front. Clicking and typing already do this. ${RESULT}`, S({ window: NAMED_WINDOW }, ['window'])),
  act('cu_move_window', 'Move a window to logical desktop coordinates.', S({ window: NAMED_WINDOW, x: num(), y: num() }, ['window', 'x', 'y'])),
  act('cu_resize_window', 'Resize a window.', S({ window: NAMED_WINDOW, width: num(), height: num() }, ['window', 'width', 'height'])),
  act('cu_center_window', 'Center a window on a display.', S({ window: NAMED_WINDOW, monitor: { type: 'string' } }, ['window'])),
  act('cu_recover_offscreen_window', 'Bring back a window that is outside every display.', S({ window: NAMED_WINDOW, monitor: { type: 'string' } }, ['window'])),
  act('cu_move_window_to_workspace', 'Move a window to another workspace.', S({ window: NAMED_WINDOW, workspace: { type: 'string' } }, ['window', 'workspace'])),
  act('cu_select_display', 'Choose the display cu_capture_screen shows by default.', S({ display: { type: 'string' } }, ['display'])),
  see('cu_get_runtime_events', 'Read recent errors from applications, builds, the Unity Editor and the screen, with stack traces. New ones also reach you by themselves while you work.', S({ severity: { type: 'string', enum: ['error', 'warning', 'info'] }, limit: { type: 'integer', minimum: 1, maximum: 200 } })),
  see('cu_diff_observations', 'Tell whether two earlier pictures are the same.', S({ obsIdA: { type: 'string' }, obsIdB: { type: 'string' } }, ['obsIdA', 'obsIdB'])),
  act('cu_record_screen', 'Start or stop a screen recording (MP4, without sound).', S({ action: { type: 'string', enum: ['start', 'stop'] }, display: { type: 'string' } }, ['action'])),
  act('cu_live_observation', 'Keep watching the screen when no desktop action is running. Not needed: this starts by itself.', S({ action: { type: 'string', enum: ['start', 'stop'] } }, ['action'])),
  act('cu_cancel_operations', 'Cancel running desktop actions and release all keys and buttons.'),
  see('cu_opensky_status', 'Tell whether desktop control works, and why not.'),
];

/** The tools that only look. The permission gate names what the others do. */
export const COMPUTER_USE_LOOKING = new Set(COMPUTER_USE_TOOLS.filter(t => t.annotations.readOnlyHint).map(t => t.name));

export const executeComputerUseTool = (service, name, args = {}, options = {}) => service.execute(name, args, options);
