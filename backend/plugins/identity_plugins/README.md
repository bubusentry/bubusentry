# BubuSentry Identity & Directory Sync External Plugins (`bubusentry.identity_plugins`)

将继承自 `apps.identity.plugins.BaseIdentityPlugin` 的 `.py` 文件放入本目录（或通过环境变量 `BUBUSENTRY_IDENTITY_PLUGINS_DIR` 指定），重启后端后即可在 **「系统管理 → 组织与身份源」** 自动识别并可视化配置。

也可通过标准 Python 包 `pyproject.toml` 注册：

```toml
[project.entry-points."bubusentry.identity_plugins"]
my_corp_idp = "my_pkg.idp:MyCorpIdentityPlugin"
```
