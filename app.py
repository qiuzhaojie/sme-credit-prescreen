# -*- coding: utf-8 -*-
"""
主程序：页面路由 + 全部业务动作。

  /login、/logout          登录 / 登出（角色权限的入口）
  /customers              企业客户列表（增删改查，管理员专属维护）
  /applications           授信申请列表（含空数据状态）
  /applications/<id>      申请详情 + 材料清单
  /applications/<id>/ai-report   AI 预审报告（含失败/字段缺失降级）
  /applications/<id>/review      人工复核（结论落库 + AI 建议采纳记录）
  /audit                  审计日志（风控/管理员可查看）
  /assistant              智能助手工作台

权限模型：登录后按角色放行（见 auth.py 的 ROLE_PERMISSIONS 权限矩阵），
页面按钮按角色显隐，服务端再校验一道——绕过前端直接发请求也会被拦截并留痕。
"""
from flask import Flask, render_template, request, redirect, url_for, flash, jsonify, session
from config import Config
from models import db, Enterprise, CreditApplication, ApplicationMaterial, \
    AIReviewReport, ReviewRecord, AuditLog, User, STATUS_TEXT, TRANSITIONS, TRANSITION_ROLES
from ai_mock import mock_ai
from auth import (login_user, logout_user, is_logged_in, current_user_role,
                  current_display_name, has_permission, login_required,
                  permission_required, ROLE_TEXT)
from masking import mask_text, register_template_filters
# 智能助手的 Mock API（/api/agent/*），页面通过它调用 Agent
from ai_assistant.api import agent_api

app = Flask(__name__)
app.config.from_object(Config)

# 把 SQLAlchemy 和 Flask 应用绑定起来
db.init_app(app)

# 注册助手接口蓝图（不影响原有页面路由）
app.register_blueprint(agent_api)

# 注册脱敏过滤器：模板里 {{ 值 | sens }} 按当前角色决定是否打码
register_template_filters(app)


# ---------- 登录 / 登出 ----------
@app.route("/login", methods=["GET", "POST"])
def login():
    """账号密码登录。密码用哈希校验，登录成功后写一条审计日志。"""
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        user = User.query.filter_by(username=username).first() if username else None
        if user and user.check_password(password):
            login_user(user)
            db.session.add(AuditLog(entity_type="auth", entity_id=user.id,
                                    actor=user.display_name, actor_role=user.role,
                                    action="LOGIN", detail=f"用户 {user.username} 登录成功"))
            db.session.commit()
            flash(f"✅ 欢迎回来，{user.display_name}（{ROLE_TEXT.get(user.role, user.role)}）", "ok")
            nxt = request.args.get("next") or url_for("applications")
            # 只允许站内跳转，防止开放重定向
            if not nxt.startswith("/"):
                nxt = url_for("applications")
            return redirect(nxt)
        flash("⚠️ 账号或密码不正确", "error")
    return render_template("login.html")


@app.route("/logout")
def logout():
    """登出：清空 session，写一条审计日志。"""
    if is_logged_in():
        db.session.add(AuditLog(entity_type="auth", entity_id=session.get("user_id"),
                                actor=current_display_name(), actor_role=current_user_role(),
                                action="LOGOUT", detail="用户退出登录"))
        db.session.commit()
        logout_user()
        flash("已退出登录", "ok")
    return redirect(url_for("login"))


@app.before_request
def require_login():
    """全局登录守卫：除登录页/健康检查/静态资源外，未登录一律跳转登录页。"""
    allowed = ("login", "static", "health")
    endpoint = (request.endpoint or "").split(".")[0]
    if endpoint in allowed:
        return None
    if not is_logged_in():
        if request.path.startswith("/api/"):
            return jsonify({"code": 4001, "msg": "未登录或登录已过期", "data": None}), 401
        return redirect(url_for("login", next=request.full_path if request.query_string else request.path))
    return None


@app.context_processor
def inject_auth():
    """模板全局可用：当前用户信息 + 权限判断函数（导航与按钮显隐用）。"""
    role = current_user_role()
    return {
        "cu_name": current_display_name(),
        "cu_role": role,
        "cu_role_text": ROLE_TEXT.get(role, "") if role else "",
        "has_perm": has_permission,
    }


# ---------- 公共小工具 ----------
def write_audit(entity_type, entity_id, actor, action, detail, actor_role=None):
    """写一条审计日志。系统红线：每次状态变更必留痕。

    detail 在落库前统一脱敏——审计日志长期保存、查看范围广，只记操作不记敏感值。
    """
    log = AuditLog(entity_type=entity_type, entity_id=entity_id,
                   actor=actor, actor_role=actor_role or current_user_role() or "SYSTEM",
                   action=action, detail=mask_text(detail))
    db.session.add(log)
    # 注意：这里不 commit，由调用方统一 commit（保证"状态变更+日志"要么都成功要么都失败）


def change_status(application, target, actor, actor_role=None):
    """
    状态流转的唯一入口，带两道校验：
      1. 状态机校验（TRANSITIONS）：这个流转本身合不合法；
      2. 角色校验（TRANSITION_ROLES）：当前角色有没有资格触发这个流转。
    内部流转（actor_role 为 SYSTEM / AI）不受角色限制。
    返回 (是否成功, 提示消息)。
    """
    # ---- 第一道：状态机合法性 ----
    if not application.can_transition_to(target):
        write_audit("credit_application", application.id, actor, "BLOCKED",
                    f"非法流转被拦截：不允许从 {application.status} 变到 {target}",
                    actor_role=actor_role)
        return False, f"⚠️ 非法流转：状态「{STATUS_TEXT[application.status]}」不允许变更为「{STATUS_TEXT.get(target, target)}」，操作已被系统拦截并记入审计日志"

    # ---- 第二道：触发角色校验（内部流转不受限） ----
    allowed_roles = TRANSITION_ROLES.get(target)
    if allowed_roles is not None and actor_role not in (None, "SYSTEM", "AI"):
        if actor_role not in allowed_roles:
            write_audit("credit_application", application.id, actor, "BLOCKED",
                        f"越权流转被拦截：角色 {actor_role} 无权将状态变更为 {target}",
                        actor_role=actor_role)
            return False, f"⛔ 您的角色无权执行该状态变更（{STATUS_TEXT.get(target, target)} 需由指定角色操作），已拦截并记入审计日志"

    old = application.status
    application.status = target
    write_audit("credit_application", application.id, actor, "STATUS_CHANGE",
                f"状态从 {old} 流转到 {target}", actor_role=actor_role)
    return True, f"状态已从「{STATUS_TEXT[old]}」变更为「{STATUS_TEXT[target]}」"


# ---------- 页面1：企业客户列表（管理员维护） ----------
@app.route("/customers")
@login_required
def customers():
    """客户列表页。支持按名称搜索；搜不到时模板显示空状态。"""
    kw = request.args.get("q", "").strip()
    if kw:
        # 模糊搜索：名字里包含关键词的客户
        data = Enterprise.query.filter(Enterprise.ent_name.contains(kw)).all()
    else:
        data = Enterprise.query.order_by(Enterprise.id.desc()).all()
    return render_template("customers.html", customers=data, kw=kw)


@app.route("/customers/add", methods=["POST"])
@permission_required("customer.manage", audit_entity="enterprise")
def customer_add():
    """新增客户（CRUD - 增）。"""
    name = request.form.get("ent_name", "").strip()
    if not name:
        flash("⚠️ 企业名称不能为空", "error")
        return redirect(url_for("customers"))
    ent = Enterprise(
        ent_name=name,
        credit_code=request.form.get("credit_code", "").strip(),
        legal_rep_name=request.form.get("legal_rep_name", "").strip(),
        industry=request.form.get("industry", "").strip(),
    )
    db.session.add(ent)
    db.session.commit()
    write_audit("enterprise", ent.id, current_display_name(), "CREATE",
                f"新增企业客户：{name}")
    db.session.commit()
    flash(f"✅ 已新增客户「{name}」", "ok")
    return redirect(url_for("customers"))


@app.route("/customers/<int:cid>/edit", methods=["GET", "POST"])
@permission_required("customer.manage", audit_entity="enterprise",
                     audit_id=lambda: request.view_args.get("cid"))
def customer_edit(cid):
    """编辑客户（CRUD - 改）。"""
    ent = db.get_or_404(Enterprise, cid)
    if request.method == "POST":
        ent.ent_name = request.form.get("ent_name", ent.ent_name).strip()
        ent.credit_code = request.form.get("credit_code", "").strip()
        ent.legal_rep_name = request.form.get("legal_rep_name", "").strip()
        ent.industry = request.form.get("industry", "").strip()
        write_audit("enterprise", ent.id, current_display_name(), "UPDATE",
                    f"修改企业客户资料：{ent.ent_name}")
        db.session.commit()
        flash(f"✅ 已保存修改", "ok")
        return redirect(url_for("customers"))
    return render_template("customer_edit.html", ent=ent)


@app.route("/customers/<int:cid>/delete", methods=["POST"])
@permission_required("customer.manage", audit_entity="enterprise",
                     audit_id=lambda: request.view_args.get("cid"))
def customer_delete(cid):
    """删除客户（CRUD - 删）。有名下申请的客户不允许删，避免数据悬空。"""
    ent = db.get_or_404(Enterprise, cid)
    if ent.applications:
        flash(f"⚠️ 「{ent.ent_name}」名下有 {len(ent.applications)} 笔授信申请，不允许删除", "error")
        return redirect(url_for("customers"))
    db.session.delete(ent)
    write_audit("enterprise", ent.id, current_display_name(), "DELETE",
                f"删除企业客户：{ent.ent_name}")
    db.session.commit()
    flash(f"✅ 已删除客户「{ent.ent_name}」", "ok")
    return redirect(url_for("customers"))


# ---------- 页面2：授信申请列表 ----------
@app.route("/applications")
@app.route("/")
@login_required
def applications():
    """申请列表页。按企业名/申请号搜索；无数据时显示空数据状态。"""
    kw = request.args.get("q", "").strip()
    query = CreditApplication.query.join(Enterprise)
    if kw:
        query = query.filter((CreditApplication.app_no.contains(kw)) |
                             (Enterprise.ent_name.contains(kw)))
    data = query.order_by(CreditApplication.id.desc()).all()
    return render_template("applications.html", applications=data, kw=kw,
                           status_text=STATUS_TEXT)


# ---------- 新建申请 ----------
@app.route("/applications/new", methods=["GET", "POST"])
@permission_required("application.create")
def application_new():
    """新建授信申请：选一个客户，填金额/期限/用途。"""
    if request.method == "POST":
        ent = db.get_or_404(Enterprise, int(request.form.get("enterprise_id", 0)))

        # ---- 服务端校验（防止非法数据入库） ----
        # 页面上的 min/max 只是前端提示，关掉 JS 或直接用工具发请求就能绕过，
        # 所以后端必须再拦一道：校验不通过就返回表单，绝不执行下面的落库操作。
        # 业务约束：金额 50~500 万元，期限 1~60 个月。
        raw_amount = request.form.get("apply_amount", "").strip()
        raw_term = request.form.get("apply_term_months", "").strip()
        err = None
        try:
            amount = float(raw_amount)
            term = int(raw_term)
            if not (50 <= amount <= 500):
                err = "⚠️ 申请金额必须在 50~500 万元之间"
            elif not (1 <= term <= 60):
                err = "⚠️ 申请期限必须在 1~60 个月之间"
        except (TypeError, ValueError):
            err = "⚠️ 申请金额和期限必须是有效数字"
        if err:
            flash(err, "error")
            ents = Enterprise.query.all()
            return render_template("application_new.html", enterprises=ents)

        # 申请编号自动生成：SQ + 日期 + 当天序号
        today = "20261021"
        count = CreditApplication.query.count() + 1
        app_obj = CreditApplication(
            app_no=f"SQ{today}-{count:03d}",
            enterprise_id=ent.id,
            apply_amount=amount,
            apply_term_months=term,
            purpose=request.form.get("purpose", "").strip(),
        )
        db.session.add(app_obj)
        db.session.commit()
        write_audit("credit_application", app_obj.id, current_display_name(), "CREATE",
                    f"新建申请 {app_obj.app_no}（客户：{ent.ent_name}）")
        db.session.commit()
        flash(f"✅ 申请 {app_obj.app_no} 已创建，状态：已提交", "ok")
        return redirect(url_for("application_detail", aid=app_obj.id))
    ents = Enterprise.query.all()
    return render_template("application_new.html", enterprises=ents)


# ---------- 页面3：申请详情 + 材料清单 ----------
@app.route("/applications/<int:aid>")
@login_required
def application_detail(aid):
    """申请详情页：基本信息 + 材料清单 + 状态操作按钮 + 复核记录。"""
    app_obj = db.get_or_404(CreditApplication, aid)
    logs = AuditLog.query.filter_by(entity_type="credit_application", entity_id=aid)\
        .order_by(AuditLog.id.desc()).limit(10).all()
    return render_template("application_detail.html", a=app_obj, logs=logs,
                           status_text=STATUS_TEXT,
                           materials=app_obj.materials,
                           reviews=app_obj.review_records)


# ---------- 启动 AI 预审（联调入口） ----------
@app.route("/applications/<int:aid>/start-ai", methods=["POST"])
@permission_required("ai.run", audit_entity="credit_application",
                     audit_id=lambda: request.view_args.get("aid"))
def start_ai(aid):
    """
    启动 AI 预审：状态 SUBMITTED/AI_REVIEWING → 调用 AI 服务 → 生成报告 → AI_DONE。
    用 ?mode=fail / ?mode=missing 可模拟 AI 失败 / 字段缺失（降级演示）。
    """
    app_obj = db.get_or_404(CreditApplication, aid)
    mode = request.args.get("mode", "normal")
    role = current_user_role()

    ok, msg = change_status(app_obj, "AI_REVIEWING", "system", actor_role=role)
    if not ok:
        db.session.commit()
        flash(msg, "error")
        return redirect(url_for("application_detail", aid=aid))
    db.session.commit()  # 先把"AI预审中"落库

    try:
        result = mock_ai.analyze_application(app_obj.app_no, app_obj.materials, mode=mode)
        # 报告落库：一份申请只保留最新一份报告（1:1），旧的覆盖
        report = AIReviewReport.query.filter_by(application_id=aid).first()
        if not report:
            report = AIReviewReport(application_id=aid)
            db.session.add(report)
        report.status = "SUCCESS"
        report.integrity_json = mock_ai.safe_report_dict(result["integrity"])
        report.risk_json = mock_ai.safe_report_dict(result["risk"])
        # 字段缺失模式：AI 没返回 policy / confidence，页面要能降级展示
        report.policy_json = mock_ai.safe_report_dict(result["policy"]) if "policy" in result else None
        report.suggestion = result.get("suggestion", "")
        report.confidence = result.get("confidence")  # 缺失时为 None
        report.fail_reason = ""
        ok2, msg2 = change_status(app_obj, "AI_DONE", "ai_mock", actor_role="AI")
        db.session.commit()
        flash(f"🤖 AI 预审完成：{msg2}", "ok")
    except mock_ai.AIServiceError as e:
        # AI 挂了的降级处理：报告记为 FAILED，状态回退到 SUBMITTED，让人重试或转人工
        report = AIReviewReport.query.filter_by(application_id=aid).first()
        if not report:
            report = AIReviewReport(application_id=aid)
            db.session.add(report)
        report.status = "FAILED"
        report.fail_reason = str(e)[:200]
        # 状态回退：允许重试
        app_obj.status = "SUBMITTED"
        write_audit("credit_application", aid, "ai_mock", "AI_FAIL",
                    f"AI 预审失败：{e}，状态回退到 SUBMITTED", actor_role="AI")
        db.session.commit()
        flash(f"❌ AI 预审失败：{e}。申请已回退到「已提交」，可重试或转人工处理", "error")
    return redirect(url_for("ai_report", aid=aid) if mode != "fail"
                    else url_for("application_detail", aid=aid))


# ---------- 页面4：AI 预审报告 ----------
@app.route("/applications/<int:aid>/ai-report")
@login_required
def ai_report(aid):
    """
    AI 报告展示页。三种降级状态：
      FAILED  —— 顶部红色错误条，提供"重试"按钮
      PARTIAL —— 政策匹配/置信度区块显示"字段缺失"占位
      SUCCESS —— 正常展示
    """
    app_obj = db.get_or_404(CreditApplication, aid)
    return render_template("ai_report.html", a=app_obj,
                           report=app_obj.ai_report, status_text=STATUS_TEXT)


# ---------- 页面5：人工复核（仅审批人） ----------
@app.route("/applications/<int:aid>/review", methods=["GET", "POST"])
@login_required
def review(aid):
    """
    人工复核页：审批人填写结论 + 意见 + 对 AI 建议的采纳情况。
    结论 APPROVE → 状态 APPROVED；REJECT → REJECTED；NEED_MORE → NEED_MORE。
    三道守卫：角色（只有审批人能签）、状态（只有 MANUAL_REVIEW 能复核）、输入完整性。
    """
    app_obj = db.get_or_404(CreditApplication, aid)
    if request.method == "POST":
        # ---- 权限守卫：复核结论只能由审批人签署 ----
        if not has_permission("review.submit", current_user_role()):
            write_audit("credit_application", aid, current_display_name(), "PERMISSION_DENIED",
                        "越权复核被拦截：当前角色无复核签署权限", actor_role=current_user_role())
            db.session.commit()
            flash(f"⛔ 复核结论只能由审批人签署，您的角色（{ROLE_TEXT.get(current_user_role(), '未知')}）无权提交，"
                  f"本次操作已被拦截并记入审计日志", "error")
            return redirect(url_for("application_detail", aid=aid))

        reviewer = current_display_name() or "未知复核人"
        conclusion = request.form.get("conclusion", "")
        opinion = request.form.get("opinion", "").strip()
        ai_acceptance = request.form.get("ai_acceptance", "")
        ai_modify_note = request.form.get("ai_modify_note", "").strip()

        if not conclusion:
            flash("⚠️ 请选择复核结论", "error")
            return redirect(url_for("review", aid=aid))
        if len(opinion) < 5:
            flash("⚠️ 复核意见至少 5 个字（防止随手乱点，保证结论可追溯）", "error")
            return redirect(url_for("review", aid=aid))
        if ai_acceptance not in ("ACCEPTED", "MODIFIED", "REJECTED"):
            flash("⚠️ 请填写对 AI 建议的采纳情况（采纳 / 修改后采纳 / 不采纳）", "error")
            return redirect(url_for("review", aid=aid))
        if ai_acceptance != "ACCEPTED" and len(ai_modify_note) < 5:
            flash("⚠️ 修改后采纳或不采纳 AI 建议时，请填写至少 5 个字的说明（这是评估 AI 建议质量的关键数据）", "error")
            return redirect(url_for("review", aid=aid))
        # 状态守卫：只有「待人工复核」状态的申请才能提交复核结论，
        # 否则会出现在终态申请上反复追加复核记录的数据污染问题
        if app_obj.status != "MANUAL_REVIEW":
            flash(f"⚠️ 当前状态是「{STATUS_TEXT[app_obj.status]}」，只有「待人工复核」状态才能提交复核结论，"
                  f"本次提交已被拒绝并记入审计日志", "error")
            write_audit("credit_application", aid, reviewer, "BLOCKED",
                        f"非法复核被拦截：状态 {app_obj.status} 不允许提交复核结论",
                        actor_role=current_user_role())
            db.session.commit()
            return redirect(url_for("review", aid=aid))

        # 复核时点固定一份 AI 建议快照：以后报告被覆盖，这份快照不变，
        # "当时 AI 说了什么、人采纳了没有"永远对得上
        ai_suggestion = app_obj.ai_report.suggestion if (app_obj.ai_report and app_obj.ai_report.status == "SUCCESS") else ""

        # 结论 → 目标状态
        target = {"APPROVE": "APPROVED", "REJECT": "REJECTED", "NEED_MORE": "NEED_MORE"}.get(conclusion)
        record = ReviewRecord(application_id=aid, reviewer_name=reviewer,
                              conclusion=conclusion, opinion=opinion,
                              ai_suggestion=ai_suggestion,
                              ai_acceptance=ai_acceptance,
                              ai_modify_note=ai_modify_note if ai_acceptance != "ACCEPTED" else "")
        db.session.add(record)

        ok, msg = change_status(app_obj, target, reviewer, actor_role=current_user_role())
        db.session.commit()
        flash(msg, "ok" if ok else "error")
        return redirect(url_for("application_detail", aid=aid))
    return render_template("review.html", a=app_obj, status_text=STATUS_TEXT)

# ---------- AI预审完成 → 推进到待人工复核 ----------
@app.route("/applications/<int:aid>/to-review", methods=["POST"])
@permission_required("ai.run", audit_entity="credit_application",
                     audit_id=lambda: request.view_args.get("aid"))
def to_review(aid):
    """AI 预审通过后，由风控专员点按钮把申请推进到『待人工复核』。"""
    app_obj = db.get_or_404(CreditApplication, aid)
    ok, msg = change_status(app_obj, "MANUAL_REVIEW", "system", actor_role=current_user_role())
    db.session.commit()
    flash(msg, "ok" if ok else "error")
    return redirect(url_for("review", aid=aid))


# ---------- 非法流转演示（展示双重拦截能力） ----------
@app.route("/applications/<int:aid>/illegal-demo", methods=["POST"])
@login_required
def illegal_demo(aid):
    """
    演示用：故意尝试一个非法流转（比如把"已通过"的申请改回"AI预审中"）。
    系统会拦截并弹提示，同时把这次被拦截的尝试记入审计日志。
    """
    app_obj = db.get_or_404(CreditApplication, aid)
    target = request.form.get("target", "AI_REVIEWING")
    ok, msg = change_status(app_obj, target, current_display_name(),
                            actor_role=current_user_role())
    db.session.commit()
    flash(msg, "ok" if ok else "error")
    return redirect(url_for("application_detail", aid=aid))


# ---------- 审计日志页（风控/管理员） ----------
@app.route("/audit")
@permission_required("audit.view")
def audit():
    """审计日志列表：证明"每次操作都有留痕"。"""
    logs = AuditLog.query.order_by(AuditLog.id.desc()).limit(100).all()
    return render_template("audit.html", logs=logs)


# ---------- 404 错误页 ----------
@app.errorhandler(404)
def not_found(e):
    return render_template("404.html"), 404


# ---------- 智能助手页面 ----------
@app.route("/assistant")
@login_required
def assistant():
    """
    智能助手工作台。

    页面本身不写业务逻辑，全部经 /api/agent/chat 调用，
    这样换模型、换场景都不用改模板。
    """
    from ai_assistant.agent import list_agents

    return render_template("assistant.html", agents=list_agents(),
                           apps=CreditApplication.query.order_by(CreditApplication.id.desc()).limit(20).all())


# ---------- 健康检查 ----------
@app.route("/health")
def health():
    """健康检查接口（部署验收时用于确认启动成功）。"""
    return jsonify({"status": "UP", "project": "授信智能预审系统"})


# 程序入口
if __name__ == "__main__":
    import socket

    with app.app_context():
        db.create_all()  # 首次运行自动建表

    def port_free(p):
        """检查某个端口是否空闲（空闲返回 True）。"""
        s = socket.socket()
        s.settimeout(0.5)
        free = s.connect_ex(("127.0.0.1", p)) != 0
        s.close()
        return free

    # 首选端口 5001（避开 Mac/Windows 上常被占用的 5000）；
    # 若 5001 已被别的程序占用（常见原因：上一次的窗口没关掉），自动顺延找下一个可用端口
    port = 5001
    while not port_free(port) and port < 5110:
        port += 1

    print("=" * 54)
    print("  启动成功！请在浏览器打开：")
    print("  http://127.0.0.1:%d/applications" % port)
    print("  关闭服务：回到这个窗口按 Ctrl + C")
    if port != 5001:
        print("  提示：5001 端口被占用，已自动改用 %d" % port)
    print("=" * 54)

    # debug=True：改完代码保存会自动重启，方便调试
    # use_reloader=False：避免某些环境下启动两个进程导致端口冲突
    app.run(debug=True, port=port, use_reloader=False)
