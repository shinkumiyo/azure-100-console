(() => {
    "use strict";
    const csrfMeta = document.querySelector('meta[name="csrf-token"]');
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
                const resource = btn.dataset.grantResource || rg;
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
                } else if (action === "restore_backup" && resource === "migration" && form.elements.archive?.files?.[0] && window.crypto?.subtle) {
                    const buf = await form.elements.archive.files[0].arrayBuffer();
                    const hashBuf = await window.crypto.subtle.digest("SHA-256", buf);
                    params = { digest: Array.from(new Uint8Array(hashBuf)).map(b => b.toString(16).padStart(2, "0")).join("") };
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

    function promptAuth({ action, credential_id = 0, subscription_id = "", resource = "", params = {}, mode = "none", needPassword = true, needOtp = false }) {
        return new Promise((resolve, reject) => {
            const dialog = document.createElement("dialog");
            dialog.className = "auth-panel border-0 rounded-3 shadow p-3";
            const form = document.createElement("form");
            const title = document.createElement("h2");
            title.className = "h6 mb-2";
            title.textContent = mode === "passkey" ? "请使用 Passkey 验证操作" : "验证管理员身份";
            form.appendChild(title);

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
                pwInput.placeholder = "管理员密码";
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
                otpInput.placeholder = "6 位验证器动态码";
                otpInput.required = true;
                form.appendChild(otpInput);
            }
            form.appendChild(status);
            const actions = document.createElement("div");
            actions.className = "d-flex gap-2 justify-content-end";
            const cancelBtn = document.createElement("button");
            cancelBtn.type = "button";
            cancelBtn.className = "btn btn-sm btn-light border";
            cancelBtn.textContent = "取消";
            const okBtn = document.createElement("button");
            okBtn.type = "submit";
            okBtn.className = "btn btn-sm btn-primary";
            okBtn.textContent = mode === "passkey" ? "验证 Passkey" : "确认验证";
            actions.append(cancelBtn, okBtn);
            form.appendChild(actions);
            dialog.appendChild(form);
            document.body.appendChild(dialog);

            let settled = false;
            const done = (fn, val) => {
                if (settled) return;
                settled = true;
                if (dialog.open) dialog.close();
                dialog.remove();
                fn(val);
            };
            cancelBtn.onclick = () => done(reject, new Error("已取消验证"));
            dialog.addEventListener("cancel", () => done(reject, new Error("已取消验证")));
            form.onsubmit = async ev => {
                ev.preventDefault();
                okBtn.disabled = true;
                status.textContent = "正在验证…";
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

    window.AzureSecurity = { requestGrant, promptAuth, bindPasskeyGrantButtons };
    document.addEventListener("DOMContentLoaded", bindPasskeyGrantButtons);
})();
