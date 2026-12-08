# -*- coding: utf-8 -*-
"""
数据脱敏：统一社会信用代码、自然人姓名等敏感字段的处理规则。

三种场景三种处理（最小必要原则——谁能看什么，取决于他要不要用）：
  1. 前台显示   → 按角色决定：审批人/管理员看全值（审批要核对主体），
                   客户经理/风控专员看打码值；
  2. 日志记录   → 一律脱敏。审计日志长期保存、查看范围广，只记操作不记敏感值；
  3. AI 输入    → 一律脱敏。AI 只需要业务口径（金额/期限/状态/材料）做分析，
                   不需要证件号，从工具层出口就拦掉。
"""
import re

from auth import ROLE_APPROVER, ROLE_ADMIN

# 统一社会信用代码：18 位（数字+大写字母），如 91330100MA2TEST001
CREDIT_CODE_PATTERN = re.compile(r"\b[0-9A-Z]{18}\b")
# 手机号：1 开头的 11 位数字
PHONE_PATTERN = re.compile(r"\b1[3-9]\d{9}\b")

# 工具层出口的敏感字段名清单：出现在返回字典里就强制脱敏（防御性兜底）
SENSITIVE_KEYS = {"credit_code", "legal_rep_name", "phone", "mobile",
                  "contact_name", "id_no", "bank_account"}


def mask_credit_code(code):
    """统一社会信用代码打码：保留前 6 位和后 4 位，如 91330100****T001。"""
    if not code or len(str(code)) < 12:
        return code
    s = str(code)
    return s[:6] + "*" * (len(s) - 10) + s[-4:]


def mask_person_name(name):
    """自然人姓名打码：保留姓氏，如 张三 → 张*、欧阳奋强 → 欧**。"""
    if not name:
        return name
    s = str(name)
    if len(s) == 1:
        return s
    return s[0] + "*" * (len(s) - 1)


def mask_phone(phone):
    """手机号打码：保留前 3 位和后 4 位，如 138****5678。"""
    if not phone or len(str(phone)) != 11:
        return phone
    s = str(phone)
    return s[:3] + "****" + s[-4:]


def mask_text(text):
    """对一段自由文本整体脱敏：扫出证件号/手机号模式的片段打码（写审计日志时用）。"""
    if not text:
        return text
    s = str(text)
    s = CREDIT_CODE_PATTERN.sub(lambda m: mask_credit_code(m.group(0)), s)
    s = PHONE_PATTERN.sub(lambda m: mask_phone(m.group(0)), s)
    return s


def mask_value(key, value):
    """按字段名选择打码方式。未知字段原样返回。"""
    if value is None:
        return value
    k = (key or "").lower()
    if k == "credit_code":
        return mask_credit_code(value)
    if k in ("legal_rep_name", "contact_name"):
        return mask_person_name(value)
    if k in ("phone", "mobile"):
        return mask_phone(value)
    return value


def mask_sensitive(data):
    """
    递归脱敏一个字典/列表：键名命中 SENSITIVE_KEYS 的值一律打码。
    AI 工具层出口统一调用（tools.py），保证不管以后谁往返回值里
    加了敏感字段，到达 AI 和页面之前都已经被拦掉。
    """
    if isinstance(data, dict):
        return {k: (mask_value(k, v) if k.lower() in SENSITIVE_KEYS else mask_sensitive(v))
                for k, v in data.items()}
    if isinstance(data, list):
        return [mask_sensitive(x) for x in data]
    return data


def can_view_full_sensitive():
    """当前登录角色能否查看敏感字段全值（审批人/管理员可以）。"""
    try:
        from auth import current_user_role
        return current_user_role() in (ROLE_APPROVER, ROLE_ADMIN)
    except Exception:
        return False


def register_template_filters(app):
    """把脱敏能力注册成 Jinja 过滤器和模板全局函数，模板直接用。"""
    def sens(value):
        """模板过滤器：{{ ent.credit_code | sens }} —— 无权限的角色看到打码值。"""
        if value is None:
            return value
        if can_view_full_sensitive():
            return value
        # 同一个值可能既像证件号又像姓名，按长度选规则
        s = str(value)
        if CREDIT_CODE_PATTERN.fullmatch(s):
            return mask_credit_code(s)
        if PHONE_PATTERN.fullmatch(s):
            return mask_phone(s)
        return mask_person_name(s)

    app.jinja_env.filters["sens"] = sens
    app.jinja_env.globals["can_view_full"] = can_view_full_sensitive
