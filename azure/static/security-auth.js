(() => {
    "use strict";
    const csrfMeta = document.querySelector('meta[name="csrf-token"]');
    const label = (zh, en) => document.documentElement.lang === "en" ? en : zh;
    const csrf = () => (csrfMeta ? csrfMeta.content : "");

    async function requestGrant({ action, credential_id = 0, subscription_id = "", resource = "", params = {}, password = "", otp = "", mode = "none" }) {
        const headers = { "X-CSRFToken": csrf(), "Content-Type": "application/json", Accept: "application/json" };
        if (mode === "passkey") {
            if (!window.PublicKeyCredential?.parseRequestOptionsFromJSON) {
                throw new Error("请使用支持 Passkey 的新版浏览器。");
            }
            const beginRes = await fetch("/security/authorize", {
                method: "POST", headers,
                body: JSON.stringify({ action, step: "begin", credential_id, subscription_id, resource, params })
            });
            const beginData = await beginRes.json().catch(() => ({}));
            if (!beginRes.ok || !beginData.ok) throw new Error(beginData.error || "无法发起 Passkey 验证");
            if (beginData.grant_token) return beginData.grant_token;
            const assertion = await navigator.credentials.get({
                publicKey: PublicKeyCredential.parseRequestOptionsFromJSON(beginData.options.publicKey)
            });
            if (!assertion) throw new Error("已取消 Passkey 验证");
            const finishRes = await fetch("/security/authorize", {
                method: "POST", headers,
                body: JSON.stringify({
                    action, step: "finish", credential_id, subscription_id, resource, params,
                    credential: assertion.toJSON()
                })
            });
            const finishData = await finishRes.json().catch(() => ({}));
            if (!finishRes.ok || !finishData.ok || !finishData.grant_token) {
                throw new Error(finishData.error || "Passkey 验证失败");
            }
            return finishData.grant_token;
        }
        const res = await fetch("/security/authorize", {
            method: "POST", headers,
            body: JSON.stringify({ action, credential_id, subscription_id, resource, params, password, otp })
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok || !data.ok || !data.grant_token) {
            throw new Error(data.error || "身份验证失败");
        }
        return data.grant_token;
    }

    function bindPasskeyGrantButtons() {
        document.querySelectorAll("[data-passkey-grant-btn]").forEach(btn => {
            if (btn.dataset.boundGrant) return;
            btn.dataset.boundGrant = "1";
            btn.addEventListener("click", async () => {
                const form = btn.closest("form");
                if (!form) return;
                const status = btn.parentElement.querySelector("[data-passkey-grant-status]");
                const targetInput = form.querySelector('input[name="grant_token"]');
                const action = btn.dataset.grantAction || "delete_resource";
                const cid = Number(form.dataset.credentialId || 0);
                const subId = form.elements.expected_subscription?.value || "";
                const rg = form.elements.resource_group?.value || "";
                const item = form.elements.disk_name?.value || form.elements.ip_name?.value;
                const resource = btn.dataset.grantResource || (item ? rg + "/" + item : rg);
                let params = {};
                if (btn.dataset.grantParamsJson) {
                    try { params = JSON.parse(btn.dataset.grantParamsJson); } catch { params = {}; }
                } else if (action === "change_security" && resource === "security_policy") {
                    params = {
                        mode: String(form.elements.mode?.value || "").trim().toLowerCase(),
                        idle_timeout_minutes: String(form.elements.idle_timeout_minutes?.value || "").trim(),
                        max_session_hours: String(form.elements.max_session_hours?.value || "").trim(),
                        ip_whitelist: String(form.elements.ip_whitelist?.value || "").trim(),
                        max_concurrent_creates: String(form.elements.max_concurrent_creates?.value || "").trim(),
                        daily_create_limit: String(form.elements.daily_create_limit?.value || "").trim(),
                        high_price_threshold: String(form.elements.high_price_threshold?.value || "").trim(),
                        allow_batch_delete: Boolean(form.elements.allow_batch_delete?.checked),
                    };
                } else if (form.action.endsWith("/disk/delete")) {
                    params = { resource_group: rg, disk_name: form.elements.disk_name?.value || "" };
                } else if (form.action.endsWith("/ip/delete")) {
                    params = { resource_group: rg, ip_name: form.elements.ip_name?.value || "" };
                } else if (form.action.endsWith("/vm/delete")) {
                    params = { resource_group: rg };
                }
                btn.disabled = true;
                if (status) status.textContent = "等待 Passkey 验证…";
                try {
                    const token = await requestGrant({ action, credential_id: cid, subscription_id: subId, resource, params, mode: "passkey" });
                    if (targetInput) {
                        targetInput.value = token;
                        targetInput.disabled = false;
                    }
                    if (status) status.textContent = "Passkey 已验证（2 分钟内单次有效）";
                    const submitBtn = form.querySelector('button[type="submit"]');
                    if (submitBtn) submitBtn.disabled = false;
                } catch (err) {
                    if (status) status.textContent = err.message || "Passkey 验证失败";
                } finally {
                    btn.disabled = false;
                }
            });
        });
    }

    function promptAuth({ action, credential_id = 0, subscription_id = "", resource = "", params = {}, mode = "none", needPassword = true, needOtp = false, summary = "" }) {
        return new Promise((resolve, reject) => {
            const dialog = document.createElement("dialog");
            dialog.className = "auth-panel border-0 rounded-3 shadow p-3";
            const form = document.createElement("form");
            const title = document.createElement("h2");
            title.className = "h6 mb-2";
            title.textContent = label("确认本次操作", "Confirm this action");
            form.appendChild(title);
            const description = document.createElement("p");
            description.className = "small text-body-secondary text-break";
            description.textContent = summary || resource;
            form.appendChild(description);

            const status = document.createElement("p");
            status.className = "small text-danger mb-2";
            status.setAttribute("role", "status");

            let pwInput = null;
            let otpInput = null;
            if (mode !== "passkey" && needPassword) {
                pwInput = document.createElement("input");
                pwInput.className = "form-control form-control-sm mb-2";
                pwInput.type = "password";
                pwInput.name = "password";
                pwInput.placeholder = label("管理员密码", "Admin password");
                pwInput.autocomplete = "current-password";
                pwInput.required = true;
                form.appendChild(pwInput);
            }
            if (mode === "totp" || needOtp) {
                otpInput = document.createElement("input");
                otpInput.className = "form-control form-control-sm mb-2";
                otpInput.name = "otp";
                otpInput.inputMode = "numeric";
                otpInput.pattern = "[0-9]{6}";
                otpInput.autocomplete = "one-time-code";
                otpInput.placeholder = label("6 位验证器动态码", "6-digit authenticator code");
                otpInput.required = true;
                form.appendChild(otpInput);
            }
            form.appendChild(status);
            const actions = document.createElement("div");
            actions.className = "d-flex gap-2 justify-content-end";
            const cancelBtn = document.createElement("button");
            cancelBtn.type = "button";
            cancelBtn.className = "btn btn-sm btn-light border";
            cancelBtn.textContent = label("取消", "Cancel");
            const okBtn = document.createElement("button");
            okBtn.type = "submit";
            okBtn.className = "btn btn-sm btn-primary";
            okBtn.textContent = mode === "passkey" ? label("验证 Passkey", "Verify passkey") : label("确认验证", "Verify");
            actions.append(cancelBtn, okBtn);
            form.appendChild(actions);
            dialog.appendChild(form);
            (document.querySelector(".modal.show") || document.body).appendChild(dialog);

            let settled = false;
            const done = (fn, val) => {
                if (settled) return;
                settled = true;
                if (dialog.open) dialog.close();
                dialog.remove();
                fn(val);
            };
            const cancel = () => done(reject, new DOMException(label("已取消验证", "Cancelled"), "AbortError"));
            // Keep the underlying Bootstrap confirmation open when dismissing this dialog.
            dialog.addEventListener("keydown", event => {
                if (event.key === "Escape") event.stopPropagation();
            });
            cancelBtn.onclick = cancel;
            dialog.addEventListener("cancel", cancel);
            form.onsubmit = async ev => {
                ev.preventDefault();
                okBtn.disabled = true;
                status.textContent = label("正在验证…", "Verifying…");
                try {
                    const token = await requestGrant({
                        action, credential_id, subscription_id, resource, params, mode,
                        password: pwInput ? pwInput.value : "",
                        otp: otpInput ? otpInput.value.trim() : ""
                    });
                    done(resolve, token);
                } catch (err) {
                    status.textContent = err.message || "验证失败";
                    okBtn.disabled = false;
                }
            };
            dialog.showModal();
        });
    }

    // Prepare one grant per submission. Never reuse a grant across forms or modal targets.
    const pending = new WeakSet();
    const mutations = {
        "start": ["vm_start", "vm_power", "启动实例", "Start VM"],
        "stop": ["vm_stop", "vm_power", "停机并释放", "Deallocate VM"],
        "change-ip": ["vm_change_ip", "vm_network", "更换公网 IP", "Change public IP"],
        "nsg": ["vm_nsg", "vm_network", "更新安全组", "Update security group"],
        "ipv6": ["vm_ipv6", "vm_network", "修改双栈网络", "Change IP configuration"]
    };
    function submission(form, button) {
        const mode = document.body.dataset.factor;
        const data = new FormData(form);
        const value = name => String(data.get(name) || "").trim();
        if (mode === "passkey" && form.id === "telegram-form" && button) {
            return {mode, action:"change_security", resource:"telegram", params:{
                command:button.value, chat:button.value === "bind" ? value("chat") : "",
                options:data.getAll("options").sort()
            }};
        }
        if (mode === "passkey" && form.id === "settings-account-form") {
            return {mode, action: "change_security", resource: "account",
                    params: {username: value("username"), password_changed:
                        Boolean(data.get("new_password") || data.get("password_confirmation"))}};
        }
        if (mode === "passkey" && form.id === "backup-form" && button?.value === "create") {
            return {mode, action: "export_backup", resource: "backup:create", params: {}};
        }
        if (mode === "passkey" && form.id === "backup-form" && ["download", "delete"].includes(button?.value)) {
            return {mode, action: "change_security", resource: "backup:" + button.value, params: {file: value("file")}};
        }
        const match = new URL(form.action).pathname.match(/^\/account\/(\d+)\/vm\/(start|stop|change-ip|nsg|ipv6)$/);
        if (!match) return;
        const expose = match[2] === "nsg" && value("nsg_mode") === "all";
        if (document.body.dataset.policy !== "strict" && !expose) return;
        const [operation, action, zh, en] = mutations[match[2]];
        const params = {operation, resource_group: value("resource_group"), vm_name: value("vm_name")};
        if (operation === "vm_nsg") Object.assign(params, {nsg_mode: value("nsg_mode"), nsg_ports: data.get("nsg_ports") || ""});
        if (operation === "vm_ipv6") params.mode = value("ipv6_mode") || "enable_ipv6";
        const resource = params.resource_group + "/" + params.vm_name;
        const caption = expose ? label("放行所有入站端口", "Open all inbound ports") : label(zh, en);
        return {mode, action: expose ? "open_ports" : action, params, resource,
                credential_id: Number(match[1]), subscription_id: value("expected_subscription"),
                summary: caption + " · " + resource, needPassword: mode === "none" || expose};
    }
    document.addEventListener("submit", async event => {
        const form = event.target;
        if (!["settings-account-form", "telegram-form", "backup-form", "confirm-action-form", "nsg-rules-form", "ipv6-dualstack-form"].includes(form.id)) return;
        if (form.dataset.approved) return;
        if (pending.has(form)) { event.preventDefault(); return; }
        const button = event.submitter || (form.id === "backup-form" ? form.querySelector('[value="create"]') : null);
        const creating = form.id === "backup-form" && button?.value === "create";
        const backup = creating ? form.elements.backup_password.value : "";
        if (creating) {
            const value = backup.normalize("NFKC");
            const kinds = [/\p{Lu}/u, /\p{Ll}/u, /\p{Nd}/u, /[\p{P}\p{S}]/u].filter(re => re.test(value));
            let error = "";
            if ([...backup].length < 12 || [...value].length < 12 || [...backup].length > 256)
                error = label("备份密码需要 12–256 个字符。", "Use 12–256 characters for the backup password.");
            else if (new Set(value).size < 6)
                error = label("备份密码至少需要 6 个不同字符。", "Use at least six distinct characters.");
            else if (kinds.length < 3)
                error = label("大写字母、小写字母、数字和符号中至少使用三类。", "Use three of uppercase, lowercase, digits and symbols.");
            else if ((value + value).slice(1, -1).includes(value))
                error = label("请勿重复相同的密码片段。", "Avoid repeating the same pattern.");
            else if (backup !== form.elements.backup_confirm.value)
                error = label("两次输入的备份密码不一致。", "Backup passwords do not match.");
            form.querySelector(".grant-error").textContent = error;
            if (error) { event.preventDefault(); return; }
        }
        const spec = submission(form, button);
        if (!spec) return;
        event.preventDefault();
        pending.add(form);
        const message = form.querySelector(".grant-error") || document.createElement("p");
        message.className = "grant-error small text-danger mt-2";
        message.setAttribute("role", "alert");
        message.textContent = "";
        if (!message.isConnected) (form.querySelector(".modal-body") || form).appendChild(message);
        if (creating) message.textContent = label("请在设备上确认 Passkey…", "Confirm with your passkey…");
        try {
            const token = spec.mode === "passkey" ? await requestGrant(spec) : await promptAuth(spec);
            message.textContent = "";
            if ((creating && (backup !== form.elements.backup_password.value || backup !== form.elements.backup_confirm.value)) ||
                JSON.stringify(spec) !== JSON.stringify(submission(form, button))) {
                throw new Error(label("操作内容已变更，请重新确认。", "Details changed. Please verify again."));
            }
            const grant = document.createElement("input");
            grant.type = "hidden";
            grant.name = "grant_token";
            grant.value = token;
            const previous = form.querySelector('input[name="grant_token"]');
            if (previous) previous.disabled = true;
            form.appendChild(grant);
            try {
                pending.delete(form);
                form.dataset.approved = "1";
                form.requestSubmit(button || undefined);
            } finally {
                delete form.dataset.approved;
                grant.remove();
            }
        } catch (error) {
            message.textContent = ["AbortError", "NotAllowedError"].includes(error.name)
                ? label("验证已取消或超时，请重试。", "Verification cancelled or timed out. Try again.") : error.message;
        } finally {
            pending.delete(form);
        }
    }, true);

    window.AzureSecurity = { requestGrant, promptAuth, bindPasskeyGrantButtons };
    document.addEventListener("DOMContentLoaded", bindPasskeyGrantButtons);
})();
