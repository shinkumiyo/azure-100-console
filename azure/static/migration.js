(() => {
    const form = document.getElementById("migration-form");
    if (!form) return;
    const confirm = document.getElementById("restore-confirm");
    const preview = document.getElementById("preview-backup");
    const message = document.getElementById("migration-message");
    const csrf = document.querySelector('meta[name="csrf-token"]').content;
    const reset = () => {
        confirm.hidden = confirm.disabled = true;
        preview.hidden = false;
        confirm.querySelectorAll("input").forEach(el => el.value = "");
        message.textContent = "";
    };
    for (const name of ["archive", "backup_password"]) {
        form.elements[name].addEventListener("input", reset);
    }
    let busy = false;
    form.addEventListener("submit", async event => {
        event.preventDefault();
        if (busy) return;
        const restoring = !confirm.hidden;
        const file = form.elements.archive.files[0];
        if (!file || file.size > 64 * 1024 * 1024) {
            message.textContent = "备份文件不能超过 64 MB";
            return;
        }
        const data = new FormData(form);
        data.set("action", restoring ? "restore" : "preview");
        busy = true;
        form.querySelectorAll("button,input").forEach(el => el.disabled = true);
        message.textContent = "正在验证备份…";
        try {
            if (restoring && document.body.dataset.factor === "passkey") {
                message.textContent = document.documentElement.lang === "en"
                    ? "Confirm the restore with your passkey…" : "请在设备上确认 Passkey 以恢复备份…";
                try {
                    const hash = await crypto.subtle.digest("SHA-256", await file.arrayBuffer());
                    const digest = Array.from(new Uint8Array(hash), b => b.toString(16).padStart(2, "0")).join("");
                    const token = await window.AzureSecurity.requestGrant({
                        action: "restore_backup", resource: "migration", params: {digest}, mode: "passkey"
                    });
                    data.set("grant_token", token);
                } catch (error) {
                    message.textContent = document.documentElement.lang === "en"
                        ? "Passkey verification was not completed. Try again." : "未完成 Passkey 验证，请再次点击确认恢复。";
                    return;
                }
            }
            const response = await fetch(form.action, {method:"POST", body:data,
                headers:{"X-CSRFToken":csrf, Accept:"application/json"}});
            const result = await response.json().catch(() => ({}));
            if (!response.ok || response.redirected || (restoring ? !result.ok : !Number.isInteger(result.accounts))) {
                reset();
                message.textContent = result.error || "请刷新页面后重试";
                return;
            }
            if (restoring) {
                form.reset();
                reset();
                location.replace("/settings?tab=storage");
                return;
            }
            document.getElementById("move-accounts").textContent = result.accounts;
            document.getElementById("move-plans").textContent = result.plans;
            preview.hidden = true;
            confirm.hidden = confirm.disabled = false;
            message.textContent = "预览有效期为 5 分钟。";
        } catch {
            reset();
            message.textContent = "请刷新页面后重试";
        } finally {
            busy = false;
            form.querySelectorAll("button,input").forEach(el => el.disabled = false);
        }
    });
})();
