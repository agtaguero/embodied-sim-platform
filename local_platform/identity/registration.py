"""Project registration at the private, authenticated workbench gateway."""

from html import escape
import re

from fastapi import HTTPException
from fastapi.responses import JSONResponse, RedirectResponse
from psycopg.errors import InsufficientPrivilege, UndefinedFunction
from starlette.concurrency import run_in_threadpool

from local_platform.identity.session_pages import _document


STATES = {
    "new": "尚未提交项目申请。",
    "pending": "申请已提交，等待站点管理员审批。",
    "approved": "申请已批准。",
    "rejected": "申请已被拒绝。",
    "revoked": "项目权限已撤销。",
}
DECISIONS = {"approve": "approved", "reject": "rejected", "revoke": "revoked"}
DECISION_PATH = re.compile(r"api/auth/registrations/([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})/(approve|reject|revoke)")
PRIVATE = {"Cache-Control": "private, no-store", "Vary": "Accept"}


def query(open_directory, statement, parameters):
    try:
        with open_directory() as db:
            return db.execute(statement, parameters).fetchall()
    except (UndefinedFunction, InsufficientPrivilege):
        raise HTTPException(503, "项目注册目录尚未就绪") from None


def status(open_directory, issuer, subject, project):
    (owner, state), = query(open_directory, "SELECT * FROM workbench_registration_status(%s,%s,%s)", (issuer, subject, project))
    return owner, state or "new"


def form(action, label):
    return f'<form method="post" action="{action}"><button type="submit">{label}</button></form>'


def registration_page(project, state, member_mode, owner, entries):
    content = [f"<h1>{escape(project.name)} · 项目权限</h1>"]
    if owner:
        content.append("<p>你是站点管理员。</p>")
    if member_mode == "member" or owner:
        content.append('<p><a href="/">进入工作台</a></p>')
    elif member_mode:
        content.append("<p>此账号已有受限的项目绑定。</p>")
    else:
        content.append(f'<p role="status">{STATES[state]}</p>')
        if state == "new":
            content.append(form("/api/auth/registration", "申请加入项目"))
        elif state == "pending":
            content.append('<p><a href="/access">刷新申请状态</a></p>')
    if owner:
        content.append("<h2>项目申请</h2>")
        if not entries:
            content.append("<p>当前项目还没有申请。</p>")
        for account, email, result in entries:
            content.append(f"<section><h3>{escape(email)}</h3><p>{STATES[result]}</p>")
            base = f"/api/auth/registrations/{account}/"
            if result == "pending":
                content.extend((form(base + "approve", "批准为普通成员"), form(base + "reject", "拒绝申请")))
            elif result in {"rejected", "revoked"}:
                content.append(form(base + "approve", "重新批准为普通成员"))
            elif result == "approved":
                content.append(form(base + "revoke", "撤销项目权限"))
            content.append("</section>")
    content.append(form("/api/auth/logout", "退出登录"))
    return _document("项目权限", "".join(content))


async def handle(path, request, open_directory, identity, project, owner, state, mode, record):
    """Only the project selected by the configured HTTPS origin can be acted on."""
    issuer, subject, email = identity
    method = request.method
    claims = (issuer, subject, project.id)
    decision = DECISION_PATH.fullmatch(path)
    if path not in {"access", "api/auth/registration", "api/auth/registrations"} and not decision:
        return None
    if request.scope["raw_path"] != ("/" + path).encode() or request.url.query:
        raise HTTPException(400, "项目权限请求的路径或参数无效")
    if method == "GET" and path == "api/auth/registration":
        return JSONResponse({"project": project.id, "state": state, "access_mode": mode, "site_owner": owner}, headers=PRIVATE)
    if method == "GET" and path in {"access", "api/auth/registrations"}:
        if path == "api/auth/registrations" and not owner:
            await record("registration-review-denied", 403)
            raise HTTPException(403, "审批需要站点管理员权限")
        entries = await run_in_threadpool(query, open_directory, "SELECT * FROM review_workbench_registrations(%s,%s,%s)", claims) if owner else []
        if path == "access":
            return registration_page(project, state, mode, owner, entries)
        return JSONResponse({"items": [{"account_id": str(account), "email": mail, "state": s}
                                      for account, mail, s in entries]}, headers=PRIVATE)
    if method != "POST" or (not decision and path != "api/auth/registration"):
        raise HTTPException(405, "该项目权限操作不支持此方法")
    if request.headers.getlist("origin") != [project.origin]:
        await record("origin-check", 403)
        raise HTTPException(403, "请从本项目的 HTTPS 页面提交操作")
    if decision and not owner:
        await record("registration-review-denied", 403)
        raise HTTPException(403, "审批需要站点管理员权限")
    async for chunk in request.stream():
        if chunk:
            raise HTTPException(400, "该操作无需填写参数")
    if decision:
        account, action = decision.groups()
        rows = await run_in_threadpool(query, open_directory, "SELECT decide_workbench_registration(%s,%s,%s,%s,%s)",
                                       (*claims, account, DECISIONS[action]))
    else:
        rows = await run_in_threadpool(query, open_directory, "SELECT apply_workbench_registration(%s,%s,%s,%s)",
                                       (issuer, subject, email, project.id))
    outcome = rows[0][0]
    errors = {"denied": (403, "当前身份无法执行此操作"), "missing": (404, "项目下没有这笔申请"),
              "already_bound": (409, "此账号已有权限绑定"), "conflict": (409, "申请状态已变化，请刷新页面")}
    if outcome in errors:
        code, detail = errors[outcome]
        await record("registration-change-denied", code)
        raise HTTPException(code, detail)
    if "text/html" in request.headers.get("accept", ""):
        return RedirectResponse("/access", status_code=303, headers=PRIVATE)
    return JSONResponse({"project": project.id, "state": outcome}, headers=PRIVATE)


def signed_out_page():
    return _document("项目登录", '<h1>项目登录</h1><p>登录后可查看项目权限或申请加入。</p>'
                     '<a href="/oauth2/start?rd=%2F">登录或申请加入项目</a>')
