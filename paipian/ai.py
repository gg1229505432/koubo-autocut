"""调用 Claude 和 GPT 排片，接法与 koubo-remotion 的 ai_engine.mjs 相同，登录和模型设置共用。

Claude 用本机 claude 命令行和官方订阅账号，配置单独放在 ~/.jianying-ai/claude，
不读也不改 ~/.claude/settings.json，那里或终端里填的第三方网关不影响这里。
GPT 用 ChatGPT 应用自带的 codex 命令行和它已有的登录。两边都不需要密钥。"""
import concurrent.futures
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

from jianying_draft import binary

HOME = Path.home() / ".jianying-ai"
CLAUDE_HOME = HOME / "claude"
TIMEOUT = 300
NAMES = {"claude": "Claude", "gpt": "GPT"}
MISSING = {"claude": "没找到 claude 命令行，请先安装 Claude Code", "gpt": "没找到 ChatGPT 应用，请先安装并登录"}
LOGIN = {"claude": "Claude 还没登录，或登录过期了", "gpt": "ChatGPT 还没登录，或登录过期了"}
SYSTEM = "你在被一个程序调用，回答会直接交给程序读取。严格按要求的格式输出。没有工具可用，不能生成文件，不要寒暄。"
# 只要它写字：能跑命令、连网页、读应用的功能都关掉。各版本的功能名不一样，只关这一版有的。
CODEX_OFF = ("shell_tool", "unified_exec", "apps", "plugins", "hooks", "image_generation", "browser_use",
             "computer_use", "view_image", "multi_agent", "goals")


def settings():
    try:
        data = json.loads((HOME / "config.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def ensure():
    """只有本人能进这个文件夹。"""
    CLAUDE_HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    HOME.chmod(0o700)


def locate(provider):
    if provider not in NAMES:
        raise ValueError("请选择 Claude 或 GPT")
    name = "claude" if provider == "claude" else "codex"
    more = [Path.home() / ".local/bin" / (name + (".exe" if os.name == "nt" else ""))]
    if provider == "gpt":
        for root in (Path("/Applications"), Path.home() / "Applications"):
            more += [root / "ChatGPT.app/Contents/Resources/codex-cli/bin/codex", root / "Codex.app/Contents/Resources/codex"]
    return binary(name) or next((str(p) for p in more if p.is_file()), None)


def proxy():
    """终端里没设代理时，跟着 macOS 的系统代理走。"""
    env = os.environ
    found = env.get("https_proxy") or env.get("HTTPS_PROXY")
    if found:
        return {"https_proxy": found, "http_proxy": env.get("http_proxy") or env.get("HTTP_PROXY") or found}
    if sys.platform != "darwin":
        return {}
    try:
        out = subprocess.run(["scutil", "--proxy"], capture_output=True, timeout=5).stdout.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError):
        return {}
    got = dict(re.findall(r"\b(HTTPS\w+) : (\S+)", out))
    if got.get("HTTPSEnable") != "1" or not got.get("HTTPSProxy"):
        return {}
    url = f"http://{got['HTTPSProxy']}:{got.get('HTTPSPort', '80')}"
    return {"https_proxy": url, "http_proxy": url}


def environment(provider):
    """去掉环境里的密钥和接口地址，保证用的是登录的官方账号。"""
    if provider == "claude":
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("ANTHROPIC", "CLAUDE"))}
        return {**env, **proxy(), "CLAUDE_CONFIG_DIR": str(CLAUDE_HOME), "CLAUDE_CODE_MAX_OUTPUT_TOKENS": "64000"}
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("OPENAI_", "CODEX_")) or k == "CODEX_HOME"}
    return {**env, **proxy()}


def run(provider, args, text="", timeout=20):
    return subprocess.run(args, input=text.encode("utf-8"), capture_output=True, cwd=tempfile.gettempdir(),
                          env=environment(provider), timeout=timeout)


def state(provider):
    exe = locate(provider)
    if not exe:
        return dict(installed=False, ready=False, reason=MISSING[provider])
    try:
        if provider == "claude":
            ensure()
            p = run(provider, [exe, "auth", "status"])
            ok = re.search(rb'"loggedIn":\s*true', p.stdout) is not None
        else:
            p = run(provider, [exe, "login", "status"])
            ok = p.returncode == 0 and b"using chatgpt" in (p.stdout + p.stderr).lower()
    except (OSError, subprocess.SubprocessError):
        ok = False
    return dict(installed=True, ready=ok, reason="" if ok else LOGIN[provider])


def status():
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        return dict(zip(NAMES, pool.map(state, NAMES)))


def open_login(provider):
    """打开一个终端窗口去登录。要在浏览器里点同意，只能本人来。"""
    exe = locate(provider)
    if not exe:
        raise ValueError(MISSING[provider])
    ensure()
    args = [exe, "auth", "login", "--claudeai"] if provider == "claude" else [exe, "login"]
    if os.name == "nt":
        subprocess.Popen(args, env=environment(provider), creationflags=subprocess.CREATE_NEW_CONSOLE)
        return
    if sys.platform != "darwin":
        raise ValueError("请在终端运行 " + shlex.join(args))
    who = "Claude" if provider == "claude" else "ChatGPT"
    lines = ["#!/bin/zsh", *(f"export {k}={shlex.quote(v)}" for k, v in proxy().items())]
    if provider == "claude":
        lines += ["unset ANTHROPIC_AUTH_TOKEN ANTHROPIC_BASE_URL ANTHROPIC_API_KEY",
                  f"export CLAUDE_CONFIG_DIR={shlex.quote(str(CLAUDE_HOME))}"]
    else:
        lines.append("unset OPENAI_API_KEY OPENAI_BASE_URL CODEX_API_KEY")
    lines += ['cd "$TMPDIR"', f'echo "登录 {who}：按提示在浏览器里同意，完成后回到排片页。"', shlex.join(args),
              'echo; echo "这个窗口可以关掉了。"']
    script = HOME / f"登录{who}.command"
    script.write_text("\n".join(lines) + "\n", encoding="utf-8")
    script.chmod(0o700)
    subprocess.Popen(["open", str(script)])


def events(raw):
    for line in raw.decode("utf-8", "replace").splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if isinstance(e, dict):
            yield e


def ask_claude(exe, prompt):
    args = [exe, "-p", "--model", settings().get("claudeModel") or "opus", "--tools", "", "--strict-mcp-config",
            "--setting-sources", "", "--disable-slash-commands", "--no-session-persistence",
            "--system-prompt", SYSTEM, "--output-format", "json"]
    p = run("claude", args, prompt, TIMEOUT)
    result = next((e for e in events(p.stdout) if e.get("type") == "result"), {})
    reply = str(result.get("result") or "")
    failed = p.returncode != 0 or not result or result.get("is_error")
    return ("" if failed else reply), reply if failed and reply else p.stderr.decode("utf-8", "replace")


def ask_gpt(exe, prompt):
    listed = run("gpt", [exe, "features", "list"]).stdout.decode("utf-8", "replace").splitlines()
    have = {line.split()[0] for line in listed if line.strip() and "removed" not in line.split()}
    args = [exe, "exec", "--json", "--ephemeral", "--skip-git-repo-check", "--ignore-user-config", "--ignore-rules", "--sandbox", "read-only"]
    for key, value in (("approval_policy", "never"), ("web_search", "disabled"), ("model_reasoning_effort", "medium"), ("developer_instructions", SYSTEM)):
        args += ["-c", f"{key}={json.dumps(value, ensure_ascii=False)}"]
    for name in CODEX_OFF:
        args += ["--disable", name] if name in have else []
    if settings().get("chatgptModel"):
        args += ["--model", settings()["chatgptModel"]]
    p = run("gpt", args + ["-"], prompt, TIMEOUT)
    text, done, bad = "", False, ""
    for e in events(p.stdout):
        item = e.get("item") or {}
        if item.get("type") == "agent_message" and item.get("text"):
            text = item["text"]             # 中途可能先说一句，最后一条才是回答
        done = done or e.get("type") == "turn.completed"
        if e.get("type") == "turn.failed":
            bad = (e.get("error") or {}).get("message") or bad
        elif e.get("type") == "error":
            bad = bad or e.get("message") or ""
    return (text if done else ""), bad or p.stderr.decode("utf-8", "replace")


def ask(provider, prompt):
    exe = locate(provider)
    if not exe:
        raise ValueError(MISSING[provider])
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt.encode("utf-8")) > 1_000_000:
        raise ValueError("提示词为空或过长，请换一份较短的字幕")
    name = NAMES[provider]
    try:
        reply, why = (ask_claude if provider == "claude" else ask_gpt)(exe, prompt)
    except subprocess.TimeoutExpired as e:
        raise ValueError(f"{name} 超过 {TIMEOUT // 60} 分钟没有返回，请稍后重试") from e
    except OSError as e:
        raise ValueError(f"无法启动 {name}，请检查是否安装完整") from e
    if reply.strip():
        return reply.strip()
    why = why.strip()
    if re.search(r"not logged in|/login|log ?in again|sign in|refresh token|authenticate|unauthorized|\b401\b", why, re.I):
        raise ValueError(LOGIN[provider] + "，请重新登录")
    if re.search(r"usage limit|rate limit|\b429\b", why, re.I):
        raise ValueError(f"{name} 的额度暂时用完了：{why[:300]}")
    raise ValueError(f"{name} 没有生成结果" + (f"：{why[-400:]}" if why else "，请稍后重试"))


def extract(reply):
    """取出回答里的时间表原文。AI 反问或说明问题时返回空字符串。"""
    decoder, at = json.JSONDecoder(), reply.find("{")
    while at >= 0:
        try:
            value, end = decoder.raw_decode(reply, at)
            if isinstance(value, dict) and value:
                return reply[at:end]
        except ValueError:
            pass
        at = reply.find("{", at + 1)
    return ""
