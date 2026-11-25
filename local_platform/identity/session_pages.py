"""Standalone documents for an invited project that exposes only login and logout."""

from base64 import b64encode
from hashlib import sha256
from html import escape

from fastapi.responses import HTMLResponse


_STYLE = """
:root { color-scheme: light dark; font: 1rem/1.6 Inter, "Noto Sans CJK SC", sans-serif; }
body { margin: 0; min-height: 100svh; display: grid; place-items: center; }
main { width: min(27rem, calc(100% - 3rem)); padding: 2rem 0; }
h1 { margin: 0; font-size: 1.8rem; line-height: 1.3; }
p { margin: .8rem 0 1.5rem; }
a, button { display: inline-block; background: #2457ad; color: white; border: 0;
  border-radius: .4rem; padding: .6rem 1.1rem; font: inherit; text-decoration: none; cursor: pointer; }
:focus-visible { outline: .2rem solid #5585cf; outline-offset: .2rem; }
"""

_CHECK_SESSION = """
(async () => {
  const status = document.getElementById("status");
  const action = document.getElementById("action");
  try {
    const response = await fetch("/api/auth/session", {
      headers: {Accept: "application/json"}, credentials: "same-origin", cache: "no-store",
      redirect: "error", signal: AbortSignal.timeout(5000)
    });
    if (response.status === 401) {
      status.textContent = "当前浏览器未登录。";
    } else if (response.status === 403) {
      status.textContent = "当前账号没有此项目的会话权限。";
    } else if (response.ok && (await response.json()).authenticated === true) {
      status.textContent = "当前会话仍有效。";
      action.href = "/api/auth/session";
      action.textContent = "查看当前会话";
    } else {
      throw new Error();
    }
  } catch {
    status.textContent = "暂时无法确认会话状态。";
    action.href = "/signed-out";
    action.textContent = "重新检查";
  }
})();
"""


def _csp_hash(text):
    digest = b64encode(sha256(text.encode()).digest()).decode()
    return f"'sha256-{digest}'"


def _document(title, body, script=""):
    policy = (
        "default-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'; "
        f"connect-src 'self'; style-src {_csp_hash(_STYLE)}"
    )
    if script:
        policy += f"; script-src {_csp_hash(script)}"
        body += f"<script>{script}</script>"
    return HTMLResponse(
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{title}</title><style>{_STYLE}</style></head><body><main>{body}</main></body></html>",
        headers={
            "Cache-Control": "private, no-store",
            "Content-Security-Policy": policy,
            "Referrer-Policy": "same-origin",
            "Vary": "Accept, Sec-Fetch-Mode",
        },
    )


def login_page():
    return _document(
        "项目登录",
        '<h1>项目登录</h1><p id="status" role="status">使用受邀账号查看会话。</p>'
        '<a id="action" href="/oauth2/start?rd=%2Fapi%2Fauth%2Fsession">使用受邀账号登录</a>',
        _CHECK_SESSION,
    )


def session_page(project_name):
    return _document(
        "项目会话",
        f"<h1>已登录 {escape(project_name)}</h1><p>当前账号仅可查看本项目的会话和退出登录。</p>"
        '<form method="post" action="/api/auth/logout"><button type="submit">退出登录</button></form>',
    )
