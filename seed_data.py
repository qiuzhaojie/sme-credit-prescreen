# -*- coding: utf-8 -*-
"""
样例数据脚本：初始化一组演示数据。
运行方式：python seed_data.py
会清空旧数据并插入一套完整演示数据：3 个客户、5 笔申请（覆盖各种状态）、材料、AI 报告、复核记录、审计日志。
"""
from app import app
from models import db, Enterprise, CreditApplication, ApplicationMaterial, \
    AIReviewReport, ReviewRecord, AuditLog, User
from ai_mock import mock_ai
import json

# 演示账号：四类角色各一个，密码统一 123456（演示环境，生产环境必须改）
DEMO_USERS = [
    ("officer01",  "客户一",  "OFFICER",  "对公一部"),
    ("risk01",     "风控一",  "RISK",     "风险管理部"),
    ("approver01", "审批一",  "APPROVER", "授信审批部"),
    ("admin01",    "管理员",  "ADMIN",    "科技运维部"),
]

with app.app_context():
    # 重建全部表（本脚本按设计会清空并重灌演示数据，因此直接重建表结构，
    # 保证旧库文件缺少新字段时也能一键自愈）
    db.drop_all()
    db.create_all()
    # 清空旧数据（按依赖顺序删，先删子表）
    db.session.query(AuditLog).delete()
    db.session.query(ReviewRecord).delete()
    db.session.query(AIReviewReport).delete()
    db.session.query(ApplicationMaterial).delete()
    db.session.query(CreditApplication).delete()
    db.session.query(User).delete()
    db.session.query(Enterprise).delete()

    # ---------- 系统用户（账号密码登录用） ----------
    users = {}
    for username, name, role, dept in DEMO_USERS:
        u = User(username=username, display_name=name, role=role, dept=dept)
        u.set_password("123456")
        db.session.add(u)
        users[role] = u
    db.session.commit()

    # ---------- 企业客户 ----------
    e1 = Enterprise(ent_name="杭州联芯科技有限公司", credit_code="91330106MA2XXXXX1A",
                    legal_rep_name="张伟", industry="软件和信息技术服务业")
    e2 = Enterprise(ent_name="临安云竹农产品贸易商行", credit_code="91330112MA2XXXXX2B",
                    legal_rep_name="李芳", industry="批发和零售业")
    e3 = Enterprise(ent_name="桐庐绿源纺织有限公司", credit_code="91330109MA2XXXXX3C",
                    legal_rep_name="王强", industry="纺织业")
    db.session.add_all([e1, e2, e3])
    db.session.commit()

    def make_materials(app_id, ok_types, warn_types, miss_types):
        """快捷生成一份申请的材料清单。"""
        mats = []
        for t in ok_types:
            mats.append(ApplicationMaterial(application_id=app_id, material_type=t,
                                            file_name=f"{t}.pdf", check_status="OK"))
        for t in warn_types:
            mats.append(ApplicationMaterial(application_id=app_id, material_type=t,
                                            file_name=f"{t}.pdf", check_status="WARN",
                                            remark="版本较旧，需确认"))
        for t in miss_types:
            mats.append(ApplicationMaterial(application_id=app_id, material_type=t,
                                            file_name="", check_status="MISS",
                                            remark="客户尚未提交"))
        return mats

    # ---------- 5 笔申请，覆盖各种状态 ----------
    # 1) 已提交（还没跑 AI）
    a1 = CreditApplication(app_no="SQ20261021-001", enterprise_id=e1.id,
                           apply_amount=200, apply_term_months=12,
                           purpose="流动资金周转", status="SUBMITTED")
    # 2) AI 预审完成（有 AI 报告，等待人工复核）
    a2 = CreditApplication(app_no="SQ20261021-002", enterprise_id=e2.id,
                           apply_amount=80, apply_term_months=6,
                           purpose="收购季农产品备货", status="AI_DONE")
    # 3) 待人工复核
    a3 = CreditApplication(app_no="SQ20261020-003", enterprise_id=e1.id,
                           apply_amount=150, apply_term_months=24,
                           purpose="设备采购", status="MANUAL_REVIEW")
    # 4) 需补件（旁路状态）
    a4 = CreditApplication(app_no="SQ20261020-004", enterprise_id=e3.id,
                           apply_amount=300, apply_term_months=36,
                           purpose="厂房扩建", status="NEED_MORE")
    # 5) 已通过（终态）
    a5 = CreditApplication(app_no="SQ20261015-005", enterprise_id=e2.id,
                           apply_amount=50, apply_term_months=12,
                           purpose="门面装修", status="APPROVED")
    db.session.add_all([a1, a2, a3, a4, a5])
    db.session.commit()

    # ---------- 材料清单 ----------
    base_ok = ["营业执照", "法人身份证", "征信授权书", "银行流水"]
    db.session.add_all(make_materials(a1.id, base_ok + ["近3年财务报表"], ["纳税申报表"], ["购销合同", "公司章程"]))
    db.session.add_all(make_materials(a2.id, base_ok, [], ["近3年财务报表", "审计报告"]))
    db.session.add_all(make_materials(a3.id, base_ok + ["近3年财务报表", "购销合同"], ["纳税申报表"], []))
    db.session.add_all(make_materials(a4.id, ["营业执照", "法人身份证"], [], ["近3年财务报表", "银行流水", "经营场所证明"]))
    db.session.add_all(make_materials(a5.id, base_ok + ["近3年财务报表", "纳税申报表", "购销合同"], [], []))

    # ---------- AI 报告（给 a2 和 a3 各生成一份） ----------
    for a in (a2, a3):
        result = mock_ai.analyze_application(a.app_no, a.materials, mode="normal")
        rep = AIReviewReport(
            application_id=a.id, status="SUCCESS",
            integrity_json=json.dumps(result["integrity"], ensure_ascii=False),
            risk_json=json.dumps(result["risk"], ensure_ascii=False),
            policy_json=json.dumps(result["policy"], ensure_ascii=False),
            suggestion=result["suggestion"],
            confidence=result["confidence"],
        )
        db.session.add(rep)

    # ---------- 复核记录（a5 已通过，留一条复核记录） ----------
    db.session.add(ReviewRecord(application_id=a5.id, reviewer_name="审批一",
                                conclusion="APPROVE", opinion="客户经营稳定，流水覆盖月供 2.3 倍，同意授信 50 万。",
                                ai_suggestion="客户资质较好，建议同意授信（AI 建议快照）",
                                ai_acceptance="ACCEPTED"))

    # ---------- 审计日志（还原 5 笔申请的关键流转过程） ----------
    logs = [
        AuditLog(entity_type="credit_application", entity_id=a1.id, actor="客户经理", action="CREATE", detail="新建申请 SQ20261021-001"),
        AuditLog(entity_type="credit_application", entity_id=a2.id, actor="客户经理", action="CREATE", detail="新建申请 SQ20261021-002"),
        AuditLog(entity_type="credit_application", entity_id=a2.id, actor="system", action="STATUS_CHANGE", detail="状态从 SUBMITTED 流转到 AI_REVIEWING"),
        AuditLog(entity_type="credit_application", entity_id=a2.id, actor="ai_mock", action="STATUS_CHANGE", detail="状态从 AI_REVIEWING 流转到 AI_DONE"),
        AuditLog(entity_type="credit_application", entity_id=a3.id, actor="system", action="STATUS_CHANGE", detail="状态从 AI_DONE 流转到 MANUAL_REVIEW"),
        AuditLog(entity_type="credit_application", entity_id=a4.id, actor="ai_mock", action="STATUS_CHANGE", detail="状态从 AI_REVIEWING 流转到 NEED_MORE（材料缺失 3 项）"),
        AuditLog(entity_type="credit_application", entity_id=a5.id, actor="审批一", actor_role="APPROVER", action="STATUS_CHANGE", detail="状态从 MANUAL_REVIEW 流转到 APPROVED"),
    ]
    db.session.add_all(logs)

    db.session.commit()
    print("✅ 样例数据已写入：")
    print(f"   系统用户 {User.query.count()} 个（officer01 / risk01 / approver01 / admin01，密码 123456）")
    print(f"   企业客户 {Enterprise.query.count()} 条")
    print(f"   授信申请 {CreditApplication.query.count()} 条")
    print(f"   申请材料 {ApplicationMaterial.query.count()} 条")
    print(f"   AI 报告  {AIReviewReport.query.count()} 条")
    print(f"   复核记录 {ReviewRecord.query.count()} 条")
    print(f"   审计日志 {AuditLog.query.count()} 条")
