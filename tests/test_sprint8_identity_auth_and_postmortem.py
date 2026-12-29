"""Sprint 8 Comprehensive Tests:
- 8.1 Pluggable Enterprise Identity & Directory Sync (`apps/identity`)
- 8.2 Multi-Method Login (Mobile/Email Password Policy, IM OAuth2 SSO + JIT, Mobile IM Login Code)
- 8.3 Post-mortem Multi-Model AI Draft, Action Item Suggestion & Multi-Level Escalation Reminders (ENH-005)
"""
from __future__ import annotations

from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
from django.core.cache import cache
from django.utils import timezone

from apps.aiops.models import AiProvider, AiScenario, WorkspaceAiSettings
from apps.aiops.plugins.base import AiInvokeResult
from apps.identity.models import (
    DepartedUserPolicy,
    ExternalDeptMapping,
    ExternalUserMapping,
    IdentityProvider,
    IdentitySyncRun,
    SystemLoginPolicy,
)
from apps.identity.plugins.base import ExternalDept, ExternalUser, IdentitySyncData, OAuthUserIdentity
from apps.identity.sync_engine import run_directory_sync
from apps.incidents.models import (
    ActionItemPriority,
    ActionItemStatus,
    Incident,
    IncidentPostmortem,
    PostmortemActionItem,
    WorkspaceInsightConfig,
)
from apps.incidents.postmortem_service import scan_and_remind_action_items
from apps.notifications.models import (
    NotificationChannel,
    NotificationChannelType,
    NotificationLog,
    UserNotificationProfile,
)
from apps.notifications.notifiers.base import NotificationResult
from apps.workspace.models import WorkspaceMember, WorkspaceRole
from core.system.models import Dept, Role, Users


@pytest.fixture(autouse=True)
def _clear_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def superadmin_user(db, make_user):
    u = make_user("s8_superadmin", is_superuser=True)
    u.is_staff = True
    u.save(update_fields=["is_staff"])
    return u


@pytest.mark.django_db
class TestIdentityDirectorySyncAndAuth:
    def test_plugins_crud_encryption_and_rbac_guard(self, client_for, superadmin_user, alice):
        # Regular non-admin user blocked (403)
        r_forbid = client_for(alice).get("/api/v1/identity/providers/")
        assert r_forbid.status_code == 403

        admin_client = client_for(superadmin_user)
        r_plugins = admin_client.get("/api/v1/identity/providers/plugins/")
        assert r_plugins.status_code == 200
        plugin_types = {p["plugin_type"] for p in r_plugins.data["results"]}
        assert {
            "wecom_directory",
            "feishu_directory",
            "dingtalk_directory",
            "generic_http_directory",
            "ldap_directory",
        }.issubset(plugin_types)

        r_create = admin_client.post(
            "/api/v1/identity/providers/",
            {
                "name": "总部企业微信",
                "plugin_type": "wecom_directory",
                "config_json": {
                    "corp_id": "ww1234567890",
                    "corp_secret": "super-secret-wecom-token-9999",
                    "agent_id": "1000008",
                },
                "sso_enabled": True,
                "login_code_enabled": True,
                "departed_user_policy": DepartedUserPolicy.DISABLE,
            },
            format="json",
        )
        assert r_create.status_code == 201
        # Returned secret must be masked
        assert "super-secret" not in str(r_create.data["config_json"].get("corp_secret", ""))
        assert "****" in str(r_create.data["config_json"].get("corp_secret", ""))

        # DB stores Fernet ciphertext and decrypts accurately
        prov = IdentityProvider.objects.get(pk=r_create.data["id"])
        assert str(prov.config_json["corp_secret"]).startswith("enc::")
        assert prov.get_decrypted_config()["corp_secret"] == "super-secret-wecom-token-9999"

    def test_dry_run_full_sync_im_profile_and_departed_disable(
        self, client_for, superadmin_user, make_user
    ):
        # Pre-existing local user matched by mobile
        existing_local = make_user("local_li")
        existing_local.name = "老李"
        existing_local.mobile = "13800138001"
        existing_local.save(update_fields=["name", "mobile"])

        default_role = Role.objects.create(name="普通研发", key="s8_dev_role")
        provider = IdentityProvider.objects.create(
            name="企微组织同步测试",
            plugin_type="wecom_directory",
            config_json={"corp_id": "ww_test", "corp_secret": "enc_mock", "agent_id": "1000001"},
            root_dept_name="企微总组织",
            default_role_ids=[default_role.id],
            departed_user_policy=DepartedUserPolicy.DISABLE,
            auto_create_users=True,
            auto_update_users=True,
        )

        mock_dir = IdentitySyncData(
            departments=[
                ExternalDept(external_id="20", name="支付研发组", parent_external_id="10", sort=2),
                ExternalDept(external_id="10", name="技术中心", parent_external_id="", sort=1),
            ],
            users=[
                ExternalUser(
                    external_id="wx_li",
                    name="李四",
                    username="lisi",
                    mobile="13800138001",
                    email="li@corp.test",
                    dept_external_ids=["20"],
                    active=True,
                ),
                ExternalUser(
                    external_id="wx_wang",
                    name="王五",
                    username="wangwu",
                    mobile="13800138002",
                    email="wang@corp.test",
                    dept_external_ids=["20"],
                    active=True,
                ),
            ],
        )

        # 1. Dry-Run must NOT mutate DB
        dry_run = run_directory_sync(provider, dry_run=True, triggered_by=superadmin_user, mock_data=mock_dir)
        assert dry_run.status == "succeeded"
        assert dry_run.stats_json["depts_created"] == 2
        assert dry_run.stats_json["users_created"] == 1
        assert dry_run.stats_json["users_matched"] == 1
        assert not Users.objects.filter(username="wangwu").exists()
        assert not ExternalDeptMapping.objects.filter(provider=provider).exists()

        # 2. Real sync creates parent->child Dept tree, links existing user, creates new user & fills UserNotificationProfile
        real_run = run_directory_sync(provider, dry_run=False, triggered_by=superadmin_user, mock_data=mock_dir)
        assert real_run.status == "succeeded"
        assert ExternalDeptMapping.objects.filter(provider=provider).count() == 2

        parent_dept = ExternalDeptMapping.objects.get(provider=provider, external_dept_id="10").dept
        child_dept = ExternalDeptMapping.objects.get(provider=provider, external_dept_id="20").dept
        assert parent_dept.name == "技术中心"
        assert parent_dept.parent.name == "企微总组织"
        assert child_dept.parent_id == parent_dept.id

        existing_local.refresh_from_db()
        assert existing_local.name == "李四"
        assert existing_local.dept_id == child_dept.id
        assert UserNotificationProfile.objects.get(user=existing_local).wecom_userid == "wx_li"

        wang = Users.objects.get(username="wangwu")
        assert wang.mobile == "13800138002"
        assert wang.dept_id == child_dept.id
        assert wang.role.filter(id=default_role.id).exists()
        assert UserNotificationProfile.objects.get(user=wang).wecom_userid == "wx_wang"

        # Verify UserViewSet exposes `im_bindings` & admin override works
        admin_client = client_for(superadmin_user)
        r_user = admin_client.get(f"/api/system/user/{wang.id}/")
        assert r_user.status_code == 200
        assert r_user.data["data"]["im_bindings"]["wecom_userid"] == "wx_wang"

        # 3. Departed user handling: remove wx_wang from directory -> disabled, never physically deleted
        mock_dir_v2 = IdentitySyncData(
            departments=mock_dir.departments,
            users=[mock_dir.users[0]],
        )
        dep_run = run_directory_sync(provider, dry_run=False, triggered_by=superadmin_user, mock_data=mock_dir_v2)
        assert dep_run.status == "succeeded"
        assert dep_run.stats_json["users_departed"] == 1
        wang.refresh_from_db()
        assert wang.is_active is False
        assert ExternalUserMapping.objects.get(provider=provider, external_user_id="wx_wang").is_departed is True

    def test_mobile_im_code_login_and_sso_jit_provisioning(self, client_for, make_user):
        user = make_user("emp_zhao")
        user.name = "赵六"
        user.mobile = "13900139006"
        user.save(update_fields=["name", "mobile"])

        provider = IdentityProvider.objects.create(
            name="飞书企业登录",
            plugin_type="feishu_directory",
            config_json={"app_id": "cli_test_001", "app_secret": "sec_test_001"},
            is_active=True,
            sso_enabled=True,
            sso_auto_create_user=True,
            login_code_enabled=True,
        )
        UserNotificationProfile.objects.create(user=user, feishu_userid="ou_zhao_006")

        anon = client_for(None)
        r_opts = anon.get("/api/v1/identity/auth/options/")
        assert r_opts.status_code == 200
        assert r_opts.data["allow_mobile_code_login"] is True
        assert len(r_opts.data["sso_providers"]) == 1

        # 1. Send 6-digit login code via Feishu app bot (mocked outbound)
        sent_codes: list[str] = []

        def fake_send_code(self, config, *, external_user_id, code, expire_minutes=5):
            assert external_user_id == "ou_zhao_006"
            sent_codes.append(code)
            return True, "ok"

        with patch("apps.identity.plugins.feishu.FeishuDirectoryPlugin.send_login_code", fake_send_code):
            r_send = anon.post(
                "/api/v1/identity/auth/send-code/",
                {"mobile": "13900139006"},
                format="json",
            )
            assert r_send.status_code == 200
            assert len(sent_codes) == 1

            # Immediate resend blocked by cooldown (429)
            r_cd = anon.post(
                "/api/v1/identity/auth/send-code/",
                {"mobile": "13900139006"},
                format="json",
            )
            assert r_cd.status_code == 429

        # Wrong code rejected
        r_bad = anon.post(
            "/api/v1/identity/auth/mobile-code-login/",
            {"mobile": "13900139006", "code": "000000" if sent_codes[0] != "000000" else "999999"},
            format="json",
        )
        assert r_bad.status_code == 400

        # Valid code issues standard SimpleJWT payload & invalidates code (single-use)
        r_ok = anon.post(
            "/api/v1/identity/auth/mobile-code-login/",
            {"mobile": "13900139006", "code": sent_codes[0]},
            format="json",
        )
        assert r_ok.status_code == 200
        assert r_ok.data["code"] == 2000
        assert r_ok.data["data"]["username"] == "emp_zhao"
        assert r_ok.data["data"]["access"]

        r_replay = anon.post(
            "/api/v1/identity/auth/mobile-code-login/",
            {"mobile": "13900139006", "code": sent_codes[0]},
            format="json",
        )
        assert r_replay.status_code == 400

        # 2. SSO Authorize + Callback with JIT auto-provisioning for brand-new employee
        r_auth = anon.get(
            f"/api/v1/identity/auth/sso/{provider.id}/authorize/",
            {"redirect_uri": "http://testserver/#/login?sso_provider=1"},
        )
        assert r_auth.status_code == 200
        state_val = r_auth.data["state"]
        assert "open.feishu.cn" in r_auth.data["authorize_url"]

        def fake_exchange(self, config, *, code, redirect_uri):
            assert code == "feishu_auth_code_xyz"
            return OAuthUserIdentity(
                external_id="ou_new_jit_888",
                name="新员工小周",
                username="xiaozhou",
                mobile="13700137888",
                email="zhou@corp.test",
            )

        with patch("apps.identity.plugins.feishu.FeishuDirectoryPlugin.exchange_sso_code", fake_exchange):
            r_cb = anon.post(
                f"/api/v1/identity/auth/sso/{provider.id}/callback/",
                {
                    "code": "feishu_auth_code_xyz",
                    "state": state_val,
                    "redirect_uri": "http://testserver/#/login?sso_provider=1",
                },
                format="json",
            )
            assert r_cb.status_code == 200
            assert r_cb.data["code"] == 2000
            assert r_cb.data["data"]["username"] == "xiaozhou"
            jit_user = Users.objects.get(username="xiaozhou")
            assert UserNotificationProfile.objects.get(user=jit_user).feishu_userid == "ou_new_jit_888"

    def test_wecom_doc_96079_fallback_and_oauth_mobile_backfill(self, client_for, make_user):
        from apps.identity.plugins.wecom import WeComDirectoryPlugin

        class _FakeResp:
            def __init__(self, payload):
                self._payload = payload

            def raise_for_status(self):
                return None

            def json(self):
                return self._payload

        def fake_get(url, params=None, timeout=15):
            if url.endswith("/cgi-bin/gettoken"):
                return _FakeResp({"errcode": 0, "access_token": "tok_96079"})
            if url.endswith("/cgi-bin/department/list"):
                return _FakeResp({"errcode": 48002, "errmsg": "api forbidden"})
            if url.endswith("/cgi-bin/department/simplelist"):
                return _FakeResp({"errcode": 0, "department_id": [{"id": 1, "parentid": 0, "order": 1}, {"id": 2, "parentid": 1, "order": 2}]})
            if url.endswith("/cgi-bin/department/get"):
                did = int((params or {}).get("id"))
                return _FakeResp({"errcode": 0, "department": {"id": did, "name": "研发中心" if did == 2 else "总公司", "parentid": 1 if did == 2 else 0}})
            if url.endswith("/cgi-bin/user/list") or url.endswith("/cgi-bin/user/simplelist"):
                return _FakeResp({"errcode": 48002, "errmsg": "api forbidden"})
            if url.endswith("/cgi-bin/user/get"):
                return _FakeResp({"errcode": 0, "userid": "zhangsan", "name": "张三", "department": [2], "status": 1})
            if url.endswith("/cgi-bin/auth/getuserinfo"):
                return _FakeResp({"errcode": 0, "userid": "zhangsan", "user_ticket": "ticket_xyz"})
            raise AssertionError(f"Unexpected GET {url}")

        def fake_post(url, params=None, json=None, timeout=15):
            if url.endswith("/cgi-bin/user/list_id"):
                return _FakeResp({"errcode": 0, "dept_user": [{"userid": "zhangsan", "department": 2}], "next_cursor": ""})
            if url.endswith("/cgi-bin/auth/getuserdetail"):
                assert (json or {}).get("user_ticket") == "ticket_xyz"
                return _FakeResp({"errcode": 0, "userid": "zhangsan", "mobile": "13612345678", "email": "zs@corp.test"})
            raise AssertionError(f"Unexpected POST {url}")

        cfg = {"corp_id": "ww_96079", "corp_secret": "sec_app", "agent_id": "1000002"}
        plugin = WeComDirectoryPlugin()
        with patch("apps.identity.plugins.wecom.requests.get", fake_get), patch(
            "apps.identity.plugins.wecom.requests.post", fake_post
        ):
            data = plugin.fetch_directory(cfg)
            assert len(data.departments) == 2
            assert {d.name for d in data.departments} == {"总公司", "研发中心"}
            assert len(data.users) == 1
            assert data.users[0].external_id == "zhangsan"
            assert data.users[0].name == "张三"
            assert data.users[0].mobile == ""
            assert any("2022-06-20" in w for w in data.warnings)

            # OAuth2 exchange uses user_ticket -> getuserdetail to retrieve employee-authorized mobile
            ident = plugin.exchange_sso_code(cfg, code="code_abc", redirect_uri="http://localhost/#/login")
            assert ident.external_id == "zhangsan"
            assert ident.mobile == "13612345678"
            assert ident.email == "zs@corp.test"

        # Even before mobile is backfilled, employee can request IM login code by WeCom userid / username
        u = make_user("zhangsan")
        u.mobile = ""
        u.save(update_fields=["mobile"])
        prov = IdentityProvider.objects.create(
            name="企微96079",
            plugin_type="wecom_directory",
            config_json=cfg,
            is_active=True,
            sso_enabled=True,
            login_code_enabled=True,
        )
        UserNotificationProfile.objects.create(user=u, wecom_userid="zhangsan")
        with patch("apps.identity.plugins.wecom.WeComDirectoryPlugin.send_login_code", return_value=(True, "ok")):
            r_send = client_for(None).post(
                "/api/v1/identity/auth/send-code/",
                {"mobile": "zhangsan"},
                format="json",
            )
            assert r_send.status_code == 200

    def test_reset_password_automatically_unlocks_locked_account(
        self, client_for, superadmin_user, make_user
    ):
        locked_user = make_user("locked_emp")
        locked_user.is_active = False
        locked_user.login_error_count = 5
        locked_user.save(update_fields=["is_active", "login_error_count"])

        admin_client = client_for(superadmin_user)
        r = admin_client.put(
            f"/api/system/user/{locked_user.id}/reset_password/",
            {"newPassword": "new_md5_password_hash", "newPassword2": "new_md5_password_hash"},
            format="json",
        )
        assert r.status_code == 200
        locked_user.refresh_from_db()
        # Reset password clears login_error_count (unlocks brute-force lockout) without silently re-enabling is_active=False (S18.5 D1)
        assert locked_user.login_error_count == 0
        assert locked_user.is_active is False

        # Updating dept (and legacy dept_belong_id fallback) must persist reliably
        dept_ops = Dept.objects.create(name="运维研发", key="s8_dept_ops")
        r_upd = admin_client.put(
            f"/api/system/user/{locked_user.id}/",
            {
                "username": locked_user.username,
                "name": locked_user.name,
                "dept": dept_ops.id,
                "role": [],
                "is_active": True,
            },
            format="json",
        )
        assert r_upd.status_code == 200
        locked_user.refresh_from_db()
        assert locked_user.dept_id == dept_ops.id
        assert str(locked_user.dept_belong_id) == str(dept_ops.id)


@pytest.mark.django_db
class TestPostmortemActionClosureAndReminders:
    def _setup_postmortem(self, workspace, owner):
        inc = Incident.objects.create(
            workspace=workspace,
            incident_no="INC-S8-001",
            title="订单数据库主从延迟导致支付超时",
            severity="P0",
            status="resolved",
            assignee=owner,
            triggered_at=timezone.now() - timedelta(hours=2),
            resolved_at=timezone.now() - timedelta(hours=1),
        )
        pm = IncidentPostmortem.objects.create(
            workspace=workspace,
            incident=inc,
            title="【P0】支付超时故障复盘",
            severity="P0",
            root_cause_category="数据库/慢查询",
            impact_summary="支付成功率下降 8%",
            root_cause="核心订单表缺少联合索引导致全表扫描。",
            lessons_learned="- [ ] 上线前必须跑 SQL Explain 审核\n- [ ] 增加主从延迟 P1 告警",
            owner=owner,
        )
        return inc, pm

    def test_suggest_actions_heuristic_and_ai_and_bulk_create(self, client_for, alice, workspace_a):
        _inc, pm = self._setup_postmortem(workspace_a, alice)
        client = client_for(alice, workspace_a.id)

        # 1. Without AI provider configured -> deterministic heuristic fallback extracts `- [ ]` + category templates
        r_heur = client.post(f"/api/v1/postmortems/{pm.id}/suggest-actions/", {}, format="json")
        assert r_heur.status_code == 200
        assert r_heur.data["source"] == "heuristic"
        titles = [s["title"] for s in r_heur.data["suggestions"]]
        assert any("SQL Explain" in t for t in titles)

        # 2. With Sprint 7 AiProvider configured -> AI structured JSON extraction
        prov = AiProvider.objects.create(
            workspace=workspace_a,
            name="Mock DeepSeek",
            plugin_type="openai_compatible",
            config={"base_url": "https://api.deepseek.com/v1", "api_key": "sk-test", "model": "deepseek-chat"},
            is_active=True,
            is_default=True,
        )
        WorkspaceAiSettings.objects.update_or_create(
            workspace=workspace_a,
            defaults={"postmortem_primary_provider": prov},
        )
        fake_json = (
            '```json\n'
            '[{"title": "为 orders 表补充 (user_id, created_at) 联合索引", '
            '"description": "在线 DDL 补齐索引并压测验证 P99 < 20ms", '
            '"category": "架构加固", "priority": "P0", "suggested_due_days": 3}]\n'
            '```'
        )
        with patch(
            "apps.aiops.plugins.openai_compatible.OpenAICompatiblePlugin.invoke",
            return_value=AiInvokeResult(content=fake_json, model="deepseek-chat", usage={"total_tokens": 120}, latency_ms=50),
        ):
            r_ai = client.post(f"/api/v1/postmortems/{pm.id}/suggest-actions/", {}, format="json")
            assert r_ai.status_code == 200
            assert r_ai.data["source"] == "ai"
            assert len(r_ai.data["suggestions"]) == 1
            assert r_ai.data["suggestions"][0]["priority"] == "P0"

        with patch(
            "apps.aiops.plugins.openai_compatible.OpenAICompatiblePlugin.invoke",
            return_value=AiInvokeResult(content="## AI 复盘草稿\n- 根因：缺少联合索引", model="deepseek-chat", usage={"total_tokens": 90}, latency_ms=40),
        ):
            r_draft = client.post(f"/api/v1/postmortems/{pm.id}/ai-draft/", {}, format="json")
            assert r_draft.status_code == 200
            assert r_draft.data["source"] == "aiops_provider"
            assert "AI 复盘草稿" in r_draft.data["content"]

        # 3. Bulk create confirmed action items (supports both individual user and team/dept group assignment)
        dept_pay = Dept.objects.create(name="支付研发中心", key="s8_dept_pay")
        r_bulk = client.post(
            f"/api/v1/postmortems/{pm.id}/bulk-create-actions/",
            {
                "items": [
                    {
                        "title": "为 orders 表补充联合索引",
                        "description": "在线 DDL",
                        "category": "架构加固",
                        "priority": "P0",
                        "assignee": alice.id,
                        "due_date": (timezone.localdate() + timedelta(days=3)).isoformat(),
                    },
                    {
                        "title": "全链路慢 SQL 巡检与报警补齐",
                        "description": "由支付研发中心统一落地",
                        "category": "监控补齐",
                        "priority": "P1",
                        "assignee_dept": dept_pay.id,
                        "due_date": (timezone.localdate() + timedelta(days=5)).isoformat(),
                    },
                ]
            },
            format="json",
        )
        assert r_bulk.status_code == 201
        assert r_bulk.data["created_count"] == 2
        assert PostmortemActionItem.objects.filter(postmortem=pm).count() == 2
        dept_item = next(x for x in r_bulk.data["results"] if x["assignee_dept"] == dept_pay.id)
        assert dept_item["assignee_dept_name"] == "支付研发中心"
        assert "部门:支付研发中心" in dept_item["assignee_display"]

    def test_multi_level_escalation_reminders_and_cooldown(
        self, client_for, alice, make_user, workspace_a
    ):
        l1 = make_user("dev_l1")
        l2 = make_user("lead_l2")
        l3 = make_user("director_l3")
        for u in (l1, l2, l3):
            WorkspaceMember.objects.create(workspace=workspace_a, user=u, role_code=WorkspaceRole.MEMBER)

        _inc, pm = self._setup_postmortem(workspace_a, alice)
        channel = NotificationChannel.objects.create(
            workspace=workspace_a,
            name="复盘督办企微通道",
            channel_type=NotificationChannelType.WEBHOOK,
            config={"webhook_url": "https://mock.local/hook"},
            is_active=True,
        )
        WorkspaceInsightConfig.objects.update_or_create(
            workspace=workspace_a,
            defaults={
                "action_reminder_enabled": True,
                "action_reminder_channel": channel,
                "action_default_escalation_chain": [l2.id, l3.id],
                "action_notify_on_assign": True,
                "action_remind_before_days": 1,
                "action_overdue_policy": {
                    "high_priorities": ["P0", "P1"],
                    "high_l2_overdue_days": 1,
                    "high_l3_overdue_days": 3,
                    "low_digest_interval_days": 3,
                    "cooldown_hours": 24,
                    "workdays_only": True,
                },
            },
        )

        # Anchor to a Wednesday (workday)
        wed_dt = timezone.make_aware(datetime(2026, 12, 9, 10, 0, 0))
        wed_date = wed_dt.date()

        item_l2 = PostmortemActionItem.objects.create(
            workspace=workspace_a,
            postmortem=pm,
            title="P1 逾期 1 天应升级 L2",
            priority=ActionItemPriority.P1,
            status=ActionItemStatus.OPEN,
            assignee=l1,
            due_date=wed_date - timedelta(days=1),
        )
        item_l3 = PostmortemActionItem.objects.create(
            workspace=workspace_a,
            postmortem=pm,
            title="P0 逾期 4 天应升级 L3",
            priority=ActionItemPriority.P0,
            status=ActionItemStatus.IN_PROGRESS,
            assignee=l1,
            due_date=wed_date - timedelta(days=4),
        )

        dispatched_recipients: list[list[int]] = []

        def fake_send(self, *, channel, config, context, recipients=None, template_override=""):
            dispatched_recipients.append([u.id for u in (recipients or [])])
            return NotificationResult(success=True, recipient=",".join(u.username for u in (recipients or [])), payload=context)

        with patch("apps.notifications.plugins.base.StatelessNotifierPlugin.send", fake_send):
            res = scan_and_remind_action_items(workspace_id=workspace_a.id, now=wed_dt)
            assert res["sent"] == 2
            item_l2.refresh_from_db()
            item_l3.refresh_from_db()
            assert item_l2.current_escalation_level == 2
            assert item_l3.current_escalation_level == 3
            assert [l1.id, l2.id] in dispatched_recipients
            assert [l1.id, l2.id, l3.id] in dispatched_recipients

            # Cooldown prevents duplicate notification within 24h
            res2 = scan_and_remind_action_items(workspace_id=workspace_a.id, now=wed_dt + timedelta(hours=2))
            assert res2["sent"] == 0

            # Manual remind-now API works immediately & records NotificationLog
            client = client_for(alice, workspace_a.id)
            r_now = client.post(
                f"/api/v1/postmortem-actions/{item_l2.id}/remind-now/",
                {"escalation_level": 3, "note": "请今天下班前收口"},
                format="json",
            )
            assert r_now.status_code == 200
            assert r_now.data["dispatch"]["sent"] is True
            assert r_now.data["dispatch"]["escalation_level"] == 3
            assert NotificationLog.objects.filter(workspace=workspace_a).count() == 3

    def test_ldap_plugin_extracts_first_value_from_multivalued_ou(self):
        from types import SimpleNamespace
        from apps.identity.plugins.ldap_dir import LdapDirectoryPlugin

        class FakeAttr:
            def __init__(self, values):
                self.values = list(values)
                self.value = self.values if len(self.values) > 1 else (self.values[0] if self.values else None)

            def __str__(self):
                return str(self.values)

        dept_entry = SimpleNamespace(
            entry_dn="ou=Engineering,dc=bubusentry,dc=local",
            ou=FakeAttr(["技术中心", "Engineering"]),
            cn=FakeAttr([]),
        )
        user_entry = SimpleNamespace(
            entry_dn="uid=zhang_sre,ou=Engineering,dc=bubusentry,dc=local",
            uid=FakeAttr(["zhang_sre"]),
            cn=FakeAttr(["张明(SRE)"]),
            mobile=FakeAttr(["13800138001"]),
            mail=FakeAttr(["zhang_sre@bubusentry.local"]),
        )

        class FakeConn:
            def __init__(self):
                self.entries = []

            def search(self, base_dn, search_filter, attributes=None):
                if "organizationalUnit" in search_filter:
                    self.entries = [dept_entry]
                else:
                    self.entries = [user_entry]

            def unbind(self):
                pass

        plugin = LdapDirectoryPlugin()
        with patch.object(LdapDirectoryPlugin, "_connect", return_value=FakeConn()):
            data = plugin.fetch_directory(
                {
                    "server_uri": "ldap://127.0.0.1:1389",
                    "bind_dn": "cn=admin,dc=bubusentry,dc=local",
                    "bind_password": "secret",
                    "base_dn": "dc=bubusentry,dc=local",
                }
            )
            assert len(data.departments) == 1
            assert data.departments[0].name == "技术中心"
            assert len(data.users) == 1
            assert data.users[0].username == "zhang_sre"
            assert data.users[0].name == "张明(SRE)"
            assert data.users[0].email == "zhang_sre@bubusentry.local"

    def test_sso_authorize_fallback_uses_web_base_url_and_disabled_provider_rejects_sync(
        self, client_for, superadmin_user, settings
    ):
        from urllib.parse import parse_qs, urlparse

        settings.BUBUSENTRY_WEB_BASE_URL = "https://qa.bubusentry.com"

        prov = IdentityProvider.objects.create(
            name="企微动态地址与停用测试",
            plugin_type="wecom_directory",
            config_json={"corp_id": "ww_test", "corp_secret": "sec_test", "agent_id": "1000020"},
            is_active=True,
            sso_enabled=True,
        )

        # 1. R2.3-P2-01: Omitting ?redirect_uri= falls back to get_web_base_url (BUBUSENTRY_WEB_BASE_URL)
        anon = client_for(None)
        r_auth = anon.get(f"/api/v1/identity/auth/sso/{prov.id}/authorize/")
        assert r_auth.status_code == 200
        auth_url = r_auth.data["authorize_url"]
        redirect_param = parse_qs(urlparse(auth_url).query).get("redirect_uri", [""])[0]
        assert redirect_param == f"https://qa.bubusentry.com/?sso_provider={prov.id}"
        assert "testserver" not in redirect_param and "127.0.0.1" not in redirect_param

        # 2. R2.3-P2-02: Disabled provider rejects manual sync (sync & async) with 400
        prov.is_active = False
        prov.save(update_fields=["is_active"])
        admin_cli = client_for(superadmin_user)
        r_sync = admin_cli.post(f"/api/v1/identity/providers/{prov.id}/sync/", {}, format="json")
        assert r_sync.status_code == 400
        r_async = admin_cli.post(
            f"/api/v1/identity/providers/{prov.id}/sync/", {"async": True}, format="json"
        )
        assert r_async.status_code == 400

    def test_feishu_partial_contacts_scope_fallback_and_json_error_surface(self):
        from apps.identity.plugins.feishu import FeishuDirectoryPlugin

        class _FakeResp:
            def __init__(self, status_code, payload):
                self.status_code = status_code
                self._payload = payload

            def json(self):
                return self._payload

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise RuntimeError(f"HTTP {self.status_code}")

        def fake_get(url, headers=None, params=None, timeout=15):
            if url.endswith("/departments/0/children"):
                return _FakeResp(403, {"code": 40004, "msg": "no dept authority error"})
            if url.endswith("/contact/v3/scopes"):
                return _FakeResp(200, {"code": 0, "data": {"has_more": False, "department_ids": [], "user_ids": ["ou_partial_01"]}})
            if url.endswith("/contact/v3/users/ou_partial_01"):
                return _FakeResp(200, {"code": 0, "data": {"user": {"open_id": "ou_partial_01", "user_id": "emp_fs_1", "name": "测试飞书成员", "mobile": "+8613800001111", "department_ids": ["0"], "status": {}}}})
            raise AssertionError(f"Unexpected GET {url}")

        plugin = FeishuDirectoryPlugin()
        cfg = {"app_id": "cli_test", "app_secret": "sec_test"}
        with patch.object(FeishuDirectoryPlugin, "_get_tenant_token", return_value="tok_fs"), patch(
            "apps.identity.plugins.feishu.requests.get", side_effect=fake_get
        ):
            tc = plugin.test_connection(cfg)
            assert tc["ok"] is True
            assert tc["meta"]["scope_mode"] == "partial"
            assert tc["meta"]["authorized_user_count"] == 1

            data = plugin.fetch_directory(cfg)
            assert len(data.users) == 1
            assert data.users[0].external_id == "ou_partial_01"
            assert data.users[0].mobile == "13800001111"
            assert any("40004" in w for w in data.warnings)

        # Also verify non-40004 HTTP 400 surfaces Feishu JSON code/msg instead of raw HTTP 400
        def fake_get_denied(url, headers=None, params=None, timeout=15):
            return _FakeResp(400, {"code": 99991672, "msg": "Access denied missing contact scope"})

        with patch.object(FeishuDirectoryPlugin, "_get_tenant_token", return_value="tok_fs"), patch(
            "apps.identity.plugins.feishu.requests.get", side_effect=fake_get_denied
        ):
            with pytest.raises(RuntimeError, match="99991672"):
                plugin.fetch_directory(cfg)
