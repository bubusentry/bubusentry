"""Built-in LDAP / Active Directory Organization Sync Plugin (optional ldap3 dependency)."""
from __future__ import annotations

from typing import Any

from .base import BaseIdentityPlugin, ExternalDept, ExternalUser, IdentitySyncData


class LdapDirectoryPlugin(BaseIdentityPlugin):
    plugin_type = "ldap_directory"
    display_name = "LDAP / Active Directory 企业目录"
    description = "面向政企与金融私有化环境，从 OpenLDAP / Microsoft AD 同步组织单元（OU）与员工账号。"
    category = "directory"
    im_profile_field = ""
    supports_directory_sync = True
    supports_sso = False
    supports_login_code = False
    sensitive_keys = ("bind_password",)
    config_schema = [
        {"key": "server_uri", "label": "LDAP 服务器地址", "type": "text", "required": True, "placeholder": "ldaps://ad.corp.local:636"},
        {"key": "bind_dn", "label": "Bind DN", "type": "text", "required": True, "placeholder": "cn=readonly,dc=corp,dc=local"},
        {"key": "bind_password", "label": "Bind 密码", "type": "password", "required": True, "placeholder": "只读绑定账号密码"},
        {"key": "base_dn", "label": "Base DN", "type": "text", "required": True, "placeholder": "dc=corp,dc=local"},
        {"key": "dept_filter", "label": "部门过滤规则", "type": "text", "required": False, "default": "(objectClass=organizationalUnit)"},
        {"key": "user_filter", "label": "员工过滤规则", "type": "text", "required": False, "default": "(&(objectClass=person)(uid=*))"},
        {"key": "uid_attr", "label": "账号属性", "type": "text", "required": False, "default": "uid"},
        {"key": "name_attr", "label": "姓名属性", "type": "text", "required": False, "default": "cn"},
        {"key": "mobile_attr", "label": "手机属性", "type": "text", "required": False, "default": "mobile"},
        {"key": "email_attr", "label": "邮箱属性", "type": "text", "required": False, "default": "mail"},
    ]

    def _connect(self, config: dict[str, Any]):
        self.validate_config(config)
        try:
            import ldap3
        except ImportError as exc:
            raise RuntimeError("当前后端环境未安装 ldap3 依赖，请执行 `pip install ldap3` 后启用 LDAP 目录同步。") from exc

        server = ldap3.Server(config["server_uri"].strip(), get_info=ldap3.ALL, connect_timeout=10)
        conn = ldap3.Connection(
            server,
            user=config["bind_dn"].strip(),
            password=config["bind_password"],
            auto_bind=True,
            receive_timeout=15,
        )
        return conn

    def test_connection(self, config: dict[str, Any]) -> dict[str, Any]:
        try:
            conn = self._connect(config)
            conn.unbind()
            return {"ok": True, "detail": f"LDAP 绑定成功 ({config['server_uri']})。"}
        except Exception as exc:
            return {"ok": False, "detail": str(exc)}

    @staticmethod
    def _first_attr(entry: Any, attr_name: str) -> str:
        raw = getattr(entry, attr_name, None)
        if raw is None:
            return ""
        values = getattr(raw, "values", None)
        if isinstance(values, (list, tuple)):
            for item in values:
                text = str(item or "").strip()
                if text:
                    return text
            return ""
        val = getattr(raw, "value", raw)
        if isinstance(val, (list, tuple)):
            for item in val:
                text = str(item or "").strip()
                if text:
                    return text
            return ""
        return str(val or "").strip()

    def fetch_directory(self, config: dict[str, Any]) -> IdentitySyncData:
        conn = self._connect(config)
        base_dn = config["base_dn"].strip()
        dept_filter = str(config.get("dept_filter") or "(objectClass=organizationalUnit)").strip()
        user_filter = str(config.get("user_filter") or "(&(objectClass=person)(uid=*))").strip()
        uid_attr = str(config.get("uid_attr") or "uid").strip()
        name_attr = str(config.get("name_attr") or "cn").strip()
        mobile_attr = str(config.get("mobile_attr") or "mobile").strip()
        email_attr = str(config.get("email_attr") or "mail").strip()

        departments: list[ExternalDept] = []
        users: list[ExternalUser] = []
        try:
            conn.search(base_dn, dept_filter, attributes=["ou", "cn"])
            for entry in conn.entries:
                dn = str(entry.entry_dn)
                parts = dn.split(",", 1)
                parent_dn = parts[1] if len(parts) > 1 and parts[1].lower() != base_dn.lower() else ""
                ou_name = self._first_attr(entry, "ou") or self._first_attr(entry, "cn") or parts[0].strip()
                departments.append(ExternalDept(external_id=dn, name=ou_name, parent_external_id=parent_dn))

            conn.search(base_dn, user_filter, attributes=[uid_attr, name_attr, mobile_attr, email_attr])
            for entry in conn.entries:
                dn = str(entry.entry_dn)
                uid = self._first_attr(entry, uid_attr)
                if not uid:
                    continue
                parent_dn = dn.split(",", 1)[1] if "," in dn else ""
                users.append(
                    ExternalUser(
                        external_id=uid,
                        name=self._first_attr(entry, name_attr) or uid,
                        username=uid,
                        mobile=self._first_attr(entry, mobile_attr),
                        email=self._first_attr(entry, email_attr),
                        dept_external_ids=[parent_dn] if parent_dn and parent_dn.lower() != base_dn.lower() else [],
                        active=True,
                    )
                )
        finally:
            conn.unbind()

        return IdentitySyncData(departments=departments, users=users)
