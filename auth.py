# -*- coding: utf-8 -*-
"""
权限与登录：角色权限矩阵的唯一入口。

设计原则：
  1. 权限矩阵（ROLE_PERMISSIONS）集中在本文件，页面按钮显隐和接口校验都查这一份，
     改权限只改一处，不会出现"页面藏了按钮但接口没拦"的两张皮；
  2. 页面上的按钮隐藏只是体验层，真正的防线在服务端装饰器（permission_required）——
     就算绕过前端直接发请求，接口也会拒绝并记入审计日志；
  3. 登录状态放在 Flask session（服务端签名 Cookie），不引入额外依赖。
"""
from functools import wraps

from flask import session, redirect, url_for, flash

# ---------------- 角色常量 ----------------
ROLE_OFFICER = "OFFICER"      # 客户经理：受理申请、补件
ROLE_RISK = "RISK"            # 风控专员：跑 AI 预审、推进复核
ROLE_APPROVER = "APPROVER"    # 审批人：人工复核签署结论
ROLE_ADMIN = "ADMIN"          # 管理员：客户主档、审计日志、账号管理

ROLE_TEXT = {
    ROLE_OFFICER: "客户经理",
    ROLE_RISK: "风控专员",
    ROLE_APPROVER: "审批人",
    ROLE_ADMIN: "管理员",
}

# 系统侧执行者（不对应登录用户，状态机内部流转使用）
ACTOR_SYSTEM = "SYSTEM"
ACTOR_AI = "AI"

# ---------------- 权限矩阵 ----------------
# {权限点: 允许的角色清单}。管理员不拥有审批权：审批责任必须落到具体的人。
ROLE_PERMISSIONS = {
    "customer.manage":     [ROLE_ADMIN],            # 企业客户增删改
    "application.create":  [ROLE_OFFICER, ROLE_ADMIN],  # 新建授信申请
    "material.supplement": [ROLE_OFFICER, ROLE_ADMIN],  # 补件（NEED_MORE → SUBMITTED）
    "ai.run":              [ROLE_RISK, ROLE_ADMIN],     # 启动 AI 预审 / 推进复核
    "review.submit":       [ROLE_APPROVER],             # 提交复核结论（仅审批人）
    "audit.view":          [ROLE_RISK, ROLE_ADMIN],     # 查看审计日志
    "assistant.use":       [ROLE_OFFICER, ROLE_RISK, ROLE_APPROVER, ROLE_ADMIN],  # 智能助手全员可用
}


def roles_for(permission):
    """查某个权限点允许哪些角色。权限点不存在时一律拒绝（宁可错杀）。"""
    return ROLE_PERMISSIONS.get(permission, [])


def has_permission(permission, role):
    """判断某角色是否拥有某权限。"""
    return role in roles_for(permission)


# ---------------- 登录状态 ----------------
def login_user(user):
    """把登录用户写进 session（user_id 为主键，其余字段仅作展示）。"""
    session["user_id"] = user.id
    session["username"] = user.username
    session["display_name"] = user.display_name
    session["role"] = user.role


def logout_user():
    """清空 session 中的登录字段。"""
    for k in ("user_id", "username", "display_name", "role"):
        session.pop(k, None)


def current_user_role():
    """当前登录角色；未登录返回 None。"""
    return session.get("role")


def current_display_name():
    """当前登录人显示姓名；未登录返回空串。"""
    return session.get("display_name") or ""


def is_logged_in():
    return session.get("user_id") is not None


# ---------------- 访问控制装饰器 ----------------
def login_required(view):
    """要求登录；未登录跳转登录页并提示。"""
    @wraps(view)
    def wrapper(*args, **kwargs):
        if not is_logged_in():
            flash("⚠️ 请先登录后再操作", "error")
            return redirect(url_for("login", next=request_path()))
        return view(*args, **kwargs)
    return wrapper


def permission_required(permission, audit_entity=None, audit_id=None):
    """
    要求当前角色拥有指定权限；无权限时拒绝并写审计日志。

    audit_entity / audit_id：被拒绝操作的对象（可选），
    传入后会把这次越权尝试记入审计日志，方便事后追溯是谁在越权。
    """
    def decorator(view):
        @wraps(view)
        def wrapper(*args, **kwargs):
            role = current_user_role()
            if not has_permission(permission, role):
                # 越权尝试留痕（日志失败不影响主流程）
                try:
                    if audit_entity is not None:
                        from models import AuditLog, db
                        from masking import mask_text
                        db.session.add(AuditLog(
                            entity_type=audit_entity,
                            entity_id=audit_id() if callable(audit_id) else audit_id,
                            actor=current_display_name() or session.get("username", "未知"),
                            actor_role=role or "ANONYMOUS",
                            action="PERMISSION_DENIED",
                            detail=mask_text(f"越权尝试被拦截：角色 {role} 无权限执行「{permission}」"),
                        ))
                        db.session.commit()
                except Exception:
                    pass
                flash(f"⛔ 您的角色（{ROLE_TEXT.get(role, '未登录')}）没有执行该操作的权限，"
                      f"本次操作已被拦截并记入审计日志", "error")
                return redirect(url_for("applications"))
            return view(*args, **kwargs)
        return wrapper
    return decorator


def request_path():
    """取当前请求路径（登录后跳回原页面用）。"""
    try:
        from flask import request
        return request.full_path if request.query_string else request.path
    except Exception:
        return "/"
