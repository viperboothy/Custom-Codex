"""Short-lived, approval-gated native desktop helpers and the local MCP transport."""
import base64
from collections import deque
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
from urllib.parse import urlparse, unquote
import uuid

FIELDS = {
    'app': {'type': 'string', 'description': 'Exact app name from approved_apps'},
    'control': {'type': 'string', 'description': 'Current control id from inspect_app'},
    'text': {'type': 'string', 'minLength': 1, 'maxLength': 2000},
}
SPECS = {
    'approved_apps': ('List names of approved running applications.', []),
    'inspect_app': ('Read accessible controls of one approved app. Use before clicking or typing.', ['app']),
    'click': ('Activate a named control via its default accessibility action.', ['app', 'control']),
    'type_text': ('Insert text in an editable control. Appends on Windows and macOS.', ['app', 'control', 'text']),
    'screenshot': ('Ask the user to choose a screenshot to share through the desktop portal.', []),
}
TOOLS = [{'name': name, 'description': description, 'inputSchema': {
          'type': 'object', 'properties': {f: FIELDS[f] for f in fields},
          'required': fields, 'additionalProperties': False}}
         for name, (description, fields) in SPECS.items()]


WEB_TOOL = {"name": "verify_website",
            "description": "Check the user-selected local web page on desktop, tablet and phone. Returns browser diagnostics and saved test results, without page contents or screenshots.",
            "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}}


def mcp(address, access="desktop"):
    tools = (TOOLS if access in ("desktop", "both") else []) + ([WEB_TOOL] if access in ("browser", "both") else [])
    for line in sys.stdin:
        msg = json.loads(line)
        if 'id' not in msg:
            continue
        reply = {'jsonrpc': '2.0', 'id': msg['id']}
        method = msg.get('method')
        if method == 'initialize':
            reply['result'] = {'protocolVersion': msg['params']['protocolVersion'],
                               'capabilities': {'tools': {}},
                               'serverInfo': {'name': 'custom_pc', 'version': '1.0'}}
        elif method == 'tools/list':
            reply['result'] = {'tools': tools}
        elif method == 'tools/call':
            try:
                params = msg['params']
                if params['name'] not in {t['name'] for t in tools}:
                    raise ValueError("Tool not available for this request.")
                packet = json.dumps([params['name'], params.get('arguments', {})]).encode()
                if sys.platform == 'win32':
                    from multiprocessing.connection import Client
                    with Client(address, family='AF_PIPE') as client:
                        client.send_bytes(packet)
                        if not client.poll(225):
                            raise ValueError('Approval timed out.')
                        reply['result'] = json.loads(client.recv_bytes(24000000))
                else:
                    with socket.socket(socket.AF_UNIX) as client:
                        client.settimeout(225)
                        client.connect(address)
                        client.sendall(packet + b'\n')
                        with client.makefile('rb') as f:
                            reply['result'] = json.loads(f.readline(24000000))
            except Exception as exc:
                reply['result'] = {'isError': True, 'content': [{'type': 'text', 'text': str(exc)}]}
        elif method == 'ping':
            reply['result'] = {}
        else:
            reply['error'] = {'code': -32601, 'message': 'Method unavailable'}
        print(json.dumps(reply), flush=True)


def screenshot():
    if sys.platform == 'darwin':
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'selection.png'
            subprocess.run(['/usr/sbin/screencapture', '-i', '-x', '-t', 'png', str(path)], timeout=90)
            if not path.exists() or path.stat().st_size > 16000000:
                raise ValueError('Screenshot cancelled or too large.')
            return as_png(path.read_bytes())
    if sys.platform == 'win32':
        from snip import select_region
        return as_png(select_region())
    import dbus
    from dbus.mainloop.glib import DBusGMainLoop
    from gi.repository import GLib
    DBusGMainLoop(set_as_default=True)
    bus = dbus.SessionBus()
    loop = GLib.MainLoop()
    result = {}
    token = 'cc' + uuid.uuid4().hex
    sender = bus.get_unique_name()[1:].replace('.', '_')
    prefix = '/org/freedesktop/portal/desktop'
    service = 'org.freedesktop.portal.Desktop'

    def done(code, options):
        if code == 0:
            result.update(options)
        loop.quit()

    bus.add_signal_receiver(done, 'Response', 'org.freedesktop.portal.Request',
                            bus_name=service, path=f'{prefix}/request/{sender}/{token}')
    obj = bus.get_object(service, prefix)
    obj.Screenshot('', {'interactive': dbus.Boolean(True), 'handle_token': token},
                   dbus_interface='org.freedesktop.portal.Screenshot')
    GLib.timeout_add_seconds(90, loop.quit)
    loop.run()
    if 'uri' not in result:
        raise ValueError('Screen sharing cancelled or timed out.')
    uri = urlparse(str(result['uri']))
    path = Path(unquote(uri.path))
    if uri.scheme != 'file' or path.stat().st_size > 16_000_000:
        raise ValueError('Choose a smaller local screenshot.')
    return as_png(path.read_bytes())


def as_png(data):
    if len(data) > 16000000:
        raise ValueError('Choose a smaller area.')
    if not data.startswith(b'\x89PNG\r\n\x1a\n'):
        raise ValueError('The desktop did not return a PNG.')
    return {'type': 'image', 'data': base64.b64encode(data).decode(), 'mimeType': 'image/png'}


def accessible(action, args):
    if sys.platform in ('darwin', 'win32'):
        return native_accessible(action, args)
    from linux_ui import require
    require('Atspi', '2.0')
    from gi.repository import Atspi
    Atspi.init()
    Atspi.set_timeout(1200, 2500)
    desktop = Atspi.get_desktop(0)
    apps = {}
    for i in range(desktop.get_child_count()):
        try:
            app = desktop.get_child_at_index(i)
            name = app.get_name()
            if name and name.casefold() not in ('custom-codex', 'custom codex'):
                apps.setdefault(name, []).append(app)
        except Exception:
            continue
    if action == 'list':
        return sorted(apps)
    targets = apps.get(args['app'], [])
    if len(targets) != 1:
        raise ValueError('Open exactly one instance of the approved accessible application.')
    root = targets[0]

    def describe(obj):
        role = obj.get_role_name()
        # Use the non-localized role name. A newer desktop typelib can contain
        # roles the installed client library cannot convert to enum values.
        if not role or 'password' in role.casefold():
            return None
        name = (obj.get_name() or '')[:140]
        ident = f'{obj.get_process_id()}:{obj.path}'
        return {'control': ident, 'role': role, 'name': name}

    if action == 'inspect_app':
        nodes = deque([root])
        found = []
        for _ in range(600):
            if not nodes or len(found) >= 180:
                break
            obj = nodes.popleft()
            try:
                info = describe(obj)
                if not info:
                    continue
                if info['name'] or obj.get_state_set().contains(Atspi.StateType.EDITABLE):
                    found.append(info)
                for n in range(min(120, obj.get_child_count())):
                    child = obj.get_child_at_index(n)
                    if child is not None:
                        nodes.append(child)
            except Exception:
                continue
        return found

    # Resolve the same object again after approval. Never type into global focus.
    target = None
    nodes = deque([root])
    for _ in range(600):
        if not nodes:
            break
        obj = nodes.popleft()
        try:
            info = describe(obj)
            if not info:
                continue
            if info['control'] == args['control']:
                target = obj
                break
            for n in range(min(120, obj.get_child_count())):
                child = obj.get_child_at_index(n)
                if child is not None:
                    nodes.append(child)
        except Exception:
            continue
    else:
        raise ValueError('Control search limit reached. Inspect the app again.')
    if target is None or info != args['expected']:
        raise ValueError('The control changed. Inspect the app again.')
    obj = target
    if action == 'click':
        if not Atspi.Action.get_n_actions(obj) or not Atspi.Action.do_action(obj, 0):
            raise ValueError('The control has no available default action.')
    elif action == 'type_text':
        if not obj.get_state_set().contains(Atspi.StateType.EDITABLE):
            raise ValueError('This field is not editable.')
        pos = Atspi.Text.get_caret_offset(obj)
        value = args['text']
        if pos < 0 or not Atspi.EditableText.insert_text(obj, pos, value, len(value.encode())):
            raise ValueError('The app declined text insertion.')
    return 'Action performed.'


def native_accessible(action, args):
    # Pass untrusted application text only as data, never as script or command arguments.
    folder = Path(__file__).resolve().parent
    if sys.platform == 'win32':
        from win_controls import operate
        return operate(action, args)
    command = ['/usr/bin/osascript', '-l', 'JavaScript', str(folder / 'controls.js')]
    done = subprocess.run(command, input=json.dumps([action, args]), timeout=20, capture_output=True,
                          text=True, encoding='utf8', errors='replace')
    if done.returncode:
        raise ValueError('Accessibility unavailable. Check system permissions and reopen the target app.')
    try:
        out = json.loads(done.stdout)
    except ValueError:
        raise ValueError('Could not read the accessible controls of this application.') from None
    if out.get('error'):
        raise ValueError(out['error'])
    return out['result']


if __name__ == '__main__':
    if sys.argv[1] == 'mcp':
        mcp(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else 'desktop')
    else:
        try:
            action, args = json.load(sys.stdin)
            result = screenshot() if action == 'screenshot' else accessible(action, args)
            print(json.dumps({'result': result}))
        except ImportError:
            print(json.dumps({'error': 'Install system Python bindings for AT-SPI, GLib and D-Bus to use desktop tools.'
                              if sys.platform.startswith('linux') else 'Missing desktop runtime. Extract the full download again.'}))
        except Exception as exc:
            print(json.dumps({'error': str(exc)}))

