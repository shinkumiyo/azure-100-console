(() => {
    "use strict";
    const el = id => document.getElementById(id);
    const token = document.querySelector('meta[name="csrf-token"]').content;
    const options = el("password-options");
    if (options) {
        const group = options.querySelector("fieldset");
        const sync = () => {
            group.disabled = !options.open;
            if (group.disabled) group.querySelectorAll("input").forEach(input => {
                input.value = "";
                input.dispatchEvent(new Event("input"));
            });
        };
        options.addEventListener("toggle", sync);
        sync();
    }
    const field = el("settings-new-password");
    if (field) {
        const feedback = document.createElement("div");
        feedback.id = "password-feedback";
        feedback.className = "small text-danger mt-1";
        feedback.setAttribute("aria-live", "polite");
        field.setAttribute("aria-describedby", feedback.id);
        field.after(feedback);
        const validate = () => {
            const value = field.value.normalize("NFKC");
            const types = [/\p{Lu}/u, /\p{Ll}/u, /\p{Nd}/u, /[\p{P}\p{S}]/u];
            const en = document.documentElement.lang === "en";
            let reason = "";
            if (/^\p{Nd}+$/u.test(value)) {
                reason = en ? "Digits alone are not allowed. Add letters and symbols, or both uppercase and lowercase letters."
                            : "密码不能只用数字。请再加入字母和符号，或同时加入大小写字母。";
            } else if (value && types.filter(pattern => pattern.test(value)).length < 3) {
                reason = en ? "Use at least three of uppercase letters, lowercase letters, digits and symbols."
                            : "请至少使用大写字母、小写字母、数字、符号中的三类。";
            } else if (value && (new Set(value).size < 6 || (value + value).slice(1, -1).includes(value))) {
                reason = en ? "Use at least six distinct characters and avoid repeated blocks."
                            : "请至少使用 6 个不同字符，并避免重复同一片段。";
            }
            feedback.textContent = reason;
            field.setCustomValidity(reason);
            field.setAttribute("aria-invalid", String(Boolean(reason)));
        };
        field.addEventListener("input", validate);
        field.addEventListener("change", validate);
        new MutationObserver(validate).observe(document.documentElement, {attributes:true, attributeFilter:["lang"]});
    }
    const onboarding = Boolean(el("setup-protection"));
    const successPage = onboarding ? "/" : "/settings?tab=account";
    let timer;
    const clearSetup = () => {
        clearTimeout(timer);
        if (onboarding) el("factor-settings").hidden = false;
        el("otp-confirm").hidden = true;
        el("otp-qr").removeAttribute("src");
        el("otp-key").textContent = "";
        el("otp-code").value = "";
    };
    el("otp-back")?.addEventListener("click", clearSetup);
    async function post(action, fields = {}, login = false) {
        const res = await fetch(login ? "/security/passkey" : "/security/factor", {
            method: "POST", headers: {"X-CSRFToken":token, "Content-Type":"application/json"},
            body: JSON.stringify({action, ...fields})
        });
        if (res.status === 429) throw new Error("尝试次数过多，请稍后再试。");
        const data = await res.json().catch(() => ({}));
        if (!res.ok || res.redirected) throw new Error(data.error || "验证已过期，请刷新后重试。");
        return data;
    }
    async function run(button, fn) {
        if (!button || button.disabled) return;
        const controls = onboarding ? document.querySelectorAll("#setup-protection button") : [button];
        controls.forEach(item => { item.disabled = true; });
        el("factor-status").textContent = "正在验证…";
        try {
            await fn();
            el("factor-status").textContent = "";
        } catch (err) {
            el("factor-status").textContent = err.message || "验证失败";
        } finally {
            controls.forEach(item => { item.disabled = false; });
        }
    }
    async function passkey(data, login) {
        const parse = login ? "parseRequestOptionsFromJSON" : "parseCreationOptionsFromJSON";
        if (!window.PublicKeyCredential?.[parse]) throw new Error("请使用支持 Passkey 的新版浏览器。");
        const options = {publicKey: PublicKeyCredential[parse](data.publicKey)};
        const credential = await (login ? navigator.credentials.get(options) : navigator.credentials.create(options));
        await post(login ? "finish" : "confirm-passkey", {credential: credential.toJSON()}, login);
    }
    el("passkey-login")?.addEventListener("click", e => run(e.currentTarget, async () => {
        await passkey(await post("begin", {}, true), true);
        location.replace("/");
    }));
    el("factor-settings")?.addEventListener("submit", e => {
        e.preventDefault();
        const button = e.submitter;
        run(button, async () => {
            clearSetup();
            const password = el("factor-password")?.value || "";
            const code = el("factor-current")?.value;
            e.target.reset();
            const fields = {password, code};
            if (button.value === "disable" && document.body.dataset.factor === "passkey") {
                fields.grant_token = await window.AzureSecurity.requestGrant({
                    action: "change_security", resource: "factor:disable", mode: "passkey"
                });
            }
            const result = await post(button.value, fields);
            if (button.value === "totp") {
                el("otp-qr").src = result.qr;
                el("otp-key").textContent = result.secret;
                el("otp-confirm").hidden = false;
                if (onboarding) el("factor-settings").hidden = true;
                el("otp-code").focus();
                timer = setTimeout(() => {
                    clearSetup();
                    el("factor-status").textContent = "验证已过期，请刷新后重试。";
                }, 180000);
                return;
            }
            if (button.value === "passkey") await passkey(result, false);
            location.replace(successPage);
        });
    });
    el("otp-confirm")?.addEventListener("submit", e => {
        e.preventDefault();
        run(e.submitter, async () => {
            const code = el("otp-code").value.trim();
            await post("confirm-totp", {code});
            clearSetup();
            location.replace(successPage);
        });
    });
})();
