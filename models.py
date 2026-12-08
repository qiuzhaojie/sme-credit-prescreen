# -*- coding: utf-8 -*-

from datetime import datetime

from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import generate_password_hash, check_password_hash

db = SQLAlchemy()


# ---------- 授信申请的状态机 ----------
#   SUBMITTED(已提交) → AI_REVIEWING(AI预审中) → AI_DONE(AI预审完成)
#   → MANUAL_REVIEW(待人工复核) → APPROVED(通过) / REJECTED(拒绝)
#   NEED_MORE(需补件) 是旁路：补完件回到 SUBMITTED 重新预审
STATUS_TEXT = {
    "SUBMITTED": "已提交",
    "AI_REVIEWING": "AI预审中",
    "AI_DONE": "AI预审完成",
    "MANUAL_REVIEW": "待人工复核",
    "NEED_MORE": "需补件",
    "APPROVED": "已通过",
    "REJECTED": "已拒绝",
}

# 允许的状态流转规则：{当前状态: [允许变成的状态]}
# 不在清单里的流转一律拒绝 —— 这就是"非法流转拦截"的实现方式
TRANSITIONS = {
    "SUBMITTED":     ["AI_REVIEWING"],
    "AI_REVIEWING":  ["AI_DONE", "NEED_MORE"],
    "AI_DONE":       ["MANUAL_REVIEW"],
    "MANUAL_REVIEW": ["APPROVED", "REJECTED", "NEED_MORE"],
    "NEED_MORE":     ["SUBMITTED"],
    "APPROVED":      [],   # 终态，不允许再变
    "REJECTED":      [],   # 终态，不允许再变
}

# 允许触发各状态流转的角色（第二道校验，与 TRANSITIONS 配合使用）：
#   状态机管"这个流转合不合法"，这张表管"谁有资格触发它"。
#   目标状态不在这张表里，或取值为 None，表示仅限系统内部流转（AI 服务/系统任务）。
#   管理员不拥有复核签署权——审批责任必须落到具体的人（见 auth.py 权限矩阵）。
TRANSITION_ROLES = {
    "AI_REVIEWING":  ["RISK", "ADMIN"],       # 启动 AI 预审：风控专员
    "AI_DONE":       None,                     # AI 预审完成：仅由 AI 服务本身触发
    "MANUAL_REVIEW": ["RISK", "ADMIN"],       # 推进待人工复核：风控专员
    "APPROVED":      ["APPROVER"],             # 复核通过：审批人
    "REJECTED":      ["APPROVER"],             # 复核拒绝：审批人
    "NEED_MORE":     ["APPROVER"],             # 复核结论为需补件：审批人
    "SUBMITTED":     ["OFFICER", "ADMIN"],     # 补件完成重新提交：客户经理
}


class Enterprise(db.Model):
    """企业客户表：谁在申请贷款。"""
    __tablename__ = "enterprise"

    id = db.Column(db.Integer, primary_key=True)          # 客户主键
    ent_name = db.Column(db.String(100), nullable=False)  # 企业名称
    credit_code = db.Column(db.String(32))                # 统一社会信用代码
    legal_rep_name = db.Column(db.String(50))             # 法人代表姓名
    industry = db.Column(db.String(50))                   # 所属行业
    created_at = db.Column(db.DateTime, default=datetime.now)

    # 关联关系：一个企业可以有多个授信申请
    applications = db.relationship("CreditApplication", backref="enterprise", lazy=True)


class CreditApplication(db.Model):
    """授信申请表：系统最核心的对象，所有页面都围绕它展开。"""
    __tablename__ = "credit_application"

    id = db.Column(db.Integer, primary_key=True)
    app_no = db.Column(db.String(30), unique=True, nullable=False)   # 申请编号，如 SQ20261021-001
    enterprise_id = db.Column(db.Integer, db.ForeignKey("enterprise.id"), nullable=False)  # 哪个企业申请的（外键）
    product_code = db.Column(db.String(20), default="CREDIT_LOAN")   # 业务品种（MVP 只做信用贷）
    apply_amount = db.Column(db.Float, nullable=False)               # 申请金额（万元）
    apply_term_months = db.Column(db.Integer, default=12)            # 申请期限（月）
    purpose = db.Column(db.String(200))                              # 贷款用途
    status = db.Column(db.String(20), default="SUBMITTED", nullable=False)  # 当前状态（见 STATUS_TEXT）
    created_at = db.Column(db.DateTime, default=datetime.now)
    updated_at = db.Column(db.DateTime, default=datetime.now, onupdate=datetime.now)

    # 关联：一份申请有多份材料、一份 AI 报告（1:1）、多条复核记录
    materials = db.relationship("ApplicationMaterial", backref="application", lazy=True)
    ai_report = db.relationship("AIReviewReport", backref="application", uselist=False)
    review_records = db.relationship("ReviewRecord", backref="application", lazy=True)

    def status_text(self):
        """模板里直接显示中文状态名。"""
        return STATUS_TEXT.get(self.status, self.status)

    def can_transition_to(self, target):
        """判断当前状态能不能变到 target（状态机拦截的核心方法）。"""
        return target in TRANSITIONS.get(self.status, [])


class ApplicationMaterial(db.Model):
    """申请材料表：客户交了哪些材料、核验结果如何。"""
    __tablename__ = "application_material"

    id = db.Column(db.Integer, primary_key=True)
    application_id = db.Column(db.Integer, db.ForeignKey("credit_application.id"), nullable=False)  # 属于哪份申请
    material_type = db.Column(db.String(50), nullable=False)  # 材料类型（营业执照/财报/银行流水等）
    file_name = db.Column(db.String(200))                     # 文件名（MVP 不真正上传文件，只记名字）
    check_status = db.Column(db.String(10), default="MISS")   # 核验结论：OK / WARN / MISS
    remark = db.Column(db.String(200))                        # 备注（如"缺 2024 年年报"）


class AIReviewReport(db.Model):
    """AI 预审报告表：AI 能力的结构化输出（材料归类 / 政策匹配 / 风险画像）。"""
    __tablename__ = "ai_review_report"

    id = db.Column(db.Integer, primary_key=True)
    application_id = db.Column(db.Integer, db.ForeignKey("credit_application.id"), unique=True, nullable=False)
    status = db.Column(db.String(10), default="SUCCESS")  # SUCCESS 成功 / FAILED 失败 / PARTIAL 字段缺失
    integrity_json = db.Column(db.Text)   # 材料完整性结论（JSON 字符串，AI-Cap-01 输出）
    risk_json = db.Column(db.Text)        # 风险信号列表（JSON，AI-Cap-03 输出）
    policy_json = db.Column(db.Text)      # 政策匹配结果（JSON，AI-Cap-02 输出）
    suggestion = db.Column(db.Text)       # 预审建议文字（AI 只建议，不下最终结论）
    confidence = db.Column(db.Float)      # 置信度 0~1（低于 0.8 页面会提示转人工）
    fail_reason = db.Column(db.String(200))  # 失败原因（status=FAILED 时记录）
    created_at = db.Column(db.DateTime, default=datetime.now)

    def get_integrity(self):
        """把 JSON 字符串还原成列表，模板直接遍历。"""
        import json
        return json.loads(self.integrity_json) if self.integrity_json else []

    def get_risk(self):
        import json
        return json.loads(self.risk_json) if self.risk_json else []

    def get_policy(self):
        import json
        return json.loads(self.policy_json) if self.policy_json else []


class User(db.Model):
    """系统用户表：账号密码登录 + 角色权限的基础。

    角色取值见 auth.py 的 ROLE_* 常量，共四类：
      OFFICER（客户经理）/ RISK（风控专员）/ APPROVER（审批人）/ ADMIN（管理员）
    """
    __tablename__ = "sys_user"

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(30), unique=True, nullable=False)   # 登录账号
    password_hash = db.Column(db.String(200), nullable=False)          # 密码哈希（不存明文）
    display_name = db.Column(db.String(50), nullable=False)            # 页面显示的姓名
    role = db.Column(db.String(20), nullable=False)                    # 角色（决定权限）
    dept = db.Column(db.String(50), default="")                        # 所属部门（展示用）
    created_at = db.Column(db.DateTime, default=datetime.now)

    def set_password(self, raw_password):
        """存密码只存哈希，不存明文。"""
        self.password_hash = generate_password_hash(raw_password)

    def check_password(self, raw_password):
        """校验密码：明文和哈希比对。"""
        return check_password_hash(self.password_hash, raw_password or "")


class ReviewRecord(db.Model):
    """人工复核记录表：人的结论落库，AI 永远不替人签字（系统红线）。

    权限加固新增三个字段，把"AI 建议是否被人工采纳"也记下来，
    为后续用"AI 建议 vs 人工决议"的差异数据做效果评测提供原始记录。
    """
    __tablename__ = "review_record"

    id = db.Column(db.Integer, primary_key=True)
    application_id = db.Column(db.Integer, db.ForeignKey("credit_application.id"), nullable=False)
    reviewer_name = db.Column(db.String(50), nullable=False)   # 复核人姓名（来自登录账号）
    conclusion = db.Column(db.String(20), nullable=False)      # 结论：APPROVE / REJECT / NEED_MORE
    opinion = db.Column(db.Text)                               # 复核意见（必填）
    ai_suggestion = db.Column(db.Text)                         # 复核时点的 AI 建议快照（当时报告原文）
    ai_acceptance = db.Column(db.String(20))                   # 对 AI 建议的态度：ACCEPTED 采纳 / MODIFIED 修改后采纳 / REJECTED 不采纳
    ai_modify_note = db.Column(db.Text)                        # 采纳态度的补充说明（修改/不采纳时填写）
    created_at = db.Column(db.DateTime, default=datetime.now)


class AuditLog(db.Model):
    """审计日志表：谁、以什么角色、对什么对象、做了什么、什么时候 —— 每次状态变更必写一条。"""
    __tablename__ = "audit_log"

    id = db.Column(db.Integer, primary_key=True)
    entity_type = db.Column(db.String(30))   # 对象类型，如 credit_application
    entity_id = db.Column(db.Integer)        # 对象 id
    actor = db.Column(db.String(50))         # 操作人（登录账号的姓名 / "system" / "ai_mock"）
    actor_role = db.Column(db.String(20))    # 操作人角色（OFFICER/RISK/APPROVER/ADMIN/SYSTEM/AI）
    action = db.Column(db.String(50))        # 动作，如 STATUS_CHANGE / CREATE / BLOCKED
    detail = db.Column(db.String(300))       # 详情（如"状态从 A 改为 B"，敏感字段已脱敏）
    created_at = db.Column(db.DateTime, default=datetime.now)
