# 安全与架构演进路线

针对当前五个已知短板的持续演进说明：

1. **默认双用户进程隔离（P0-1）**：
   - 现已提供 `az100 executor-setup`（创建 `azure-exec` 用户、`/var/lib/azure-exec` 与 `azure-executor.service`），以及 `AZURE_MANAGER_EXECUTOR_DB` 独立防重放/策略账本。
   - 下一步：在独立 Linux 集成测试环境中验证默认双进程 + 物理分库安装后，再切换为默认启用（避免在未验证的情况下中断现有用户升级）。
2. **`azure/app.py` 持续模块化**：
   - 已拆出：`security_policy.py`、`executor_service.py`、`migrations.py`、`task_helpers.py`、`extra_routes.py`。
   - 下一阶段建议按 `region_check`、`cost_overview`、`fleet_inventory` 与 `cache_store` 继续拆分。
3. **前端交互统一与自动化校验**：
   - CI 新增 `frontend` job，对全部 `azure/static/*.js` 执行 `node --check`。
   - `receipt_password`（凭条查看）、`create_vm`（开机验证）与 Passkey 授权均复用 `window.AzureSecurity.promptAuth(...)` / `requestGrant(...)`。
4. **国际化（i18n）维护**：
   - 当前继续使用 `locale.js` + `data-en` 属性保证零构建依赖；后续新增页面优先使用模板 `data-en` 属性，减少全局 `MutationObserver` 字典体积。
5. **供应链与依赖升级**：
   - 新增 `.github/dependabot.yml` 与 CI `audit` job（`pip-audit -r requirements-base.txt` 提示性扫描）。
   - `Flask 2.2.5` + `Flask-SQLAlchemy 2.5.1` + `SQLAlchemy 1.4.54` 计划后续整体迁移到 `Flask 3.x` + `Flask-SQLAlchemy 3.x` + `SQLAlchemy 2.x`（需同步替换 `.query.get(...)` 与 `datetime.utcnow()`）。
