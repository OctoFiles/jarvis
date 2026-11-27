import sys

sys.path.insert(0, ".")

from jarvis.ai.tool_parser import extract_tool_call

call, rest = extract_tool_call('{"tool": "open_app", "arguments": {"name": "Chrome"}}')
assert call == {"tool": "open_app", "arguments": {"name": "Chrome"}}, call
assert rest == "", repr(rest)

call, rest = extract_tool_call('Ich oeffne das jetzt.\n{"tool":"press_key","arguments":{"keys":"ctrl+s"}}')
assert call["tool"] == "press_key" and "ctrl+s" in call["arguments"]["keys"], call
assert "oeffne" in rest.lower(), repr(rest)

fenced = 'Hier:\n```json\n{"tool":"click","arguments":{"x":100,"y":200}}\n```\nFertig.'
call, rest = extract_tool_call(fenced)
assert call["tool"] == "click" and call["arguments"]["x"] == 100, call

call, rest = extract_tool_call("Hallo, ich bin Jarvis!")
assert call is None and "Jarvis" in rest

call, rest = extract_tool_call('{"tool":"open_url","arguments":{"url":"https://x.de?a={b}"}}')
assert call["arguments"]["url"].endswith("{b}"), call

from jarvis.config.settings import Settings

s = Settings()
assert s.base_url == "http://localhost:1234/v1", s.base_url
s.update(server_port=8080)
assert s.base_url == "http://localhost:8080/v1"
loaded = Settings.load()
assert isinstance(loaded, Settings)

from jarvis.tools.safety import is_critical_process, is_script_file

assert is_critical_process("lsass.exe")
assert is_critical_process("C:\\Windows\\System32\\winlogon.exe")
assert not is_critical_process("chrome.exe")
assert is_script_file("test.bat")
assert not is_script_file("report.pdf")

from jarvis.ai.system_prompt import build_system_prompt

prompt = build_system_prompt('[{"name":"open_app"}]')
assert "Jarvis" in prompt and "open_app" in prompt and "[TOOL RESULT]" in prompt \
    and "get_latest_item" in prompt

print("ALL CORE TESTS OK")
