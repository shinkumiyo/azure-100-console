(() => {
    const form = document.getElementById("setup-credentials");
    if (!form) return;
    const { username, password, confirm } = form.elements;
    const conflict = document.getElementById("name-conflict");
    const mismatch = document.getElementById("password-mismatch");
    const rules = form.querySelectorAll("[data-rule]");
    function check() {
        const en = document.documentElement.lang === "en";
        const name = username.value.trim();
        const duplicate = username.dataset.original && name.toLowerCase() === username.dataset.original.toLowerCase();
        conflict.hidden = !duplicate;
        username.setCustomValidity(duplicate ? conflict.textContent : (!name ? (en ? "Enter a username." : "请填写用户名。") : ""));
        const raw = password.value;
        const value = raw.normalize("NFKC");
        const valid = {
            length: [...raw].length >= 12 && [...raw].length <= 256 && [...value].length >= 12 &&
                !/[\p{C}\p{Z}]/u.test(value.replaceAll(" ", "")),
            types: !/^\p{Nd}+$/u.test(value) && [/\p{Lu}/u, /\p{Ll}/u, /\p{Nd}/u, /[\p{P}\p{S}]/u].filter(r => r.test(value)).length >= 3,
            unique: new Set(value).size >= 6 && !(value + value).slice(1, -1).includes(value)
        };
        let reason = "";
        for (const rule of rules) {
            const ok = valid[rule.dataset.rule];
            rule.classList.toggle("passed", ok);
            if (!ok && !reason) reason = rule.textContent;
        }
        password.setCustomValidity(raw ? reason : "");
        mismatch.hidden = !confirm.value || confirm.value === raw;
        confirm.setCustomValidity(mismatch.hidden ? "" : mismatch.textContent);
    }
    form.querySelectorAll(".setup-secret button").forEach(button => {
        const input = document.getElementById(button.getAttribute("aria-controls"));
        button.hidden = false;
        button.addEventListener("click", () => {
            const reveal = input.type === "password";
            input.type = reveal ? "text" : "password";
            button.setAttribute("aria-pressed", String(reveal));
            button.firstElementChild.className = reveal ? "bi bi-eye-slash" : "bi bi-eye";
        });
    });
    form.addEventListener("input", check);
    form.addEventListener("change", check);
    window.addEventListener("pageshow", check);
    new MutationObserver(check).observe(document.documentElement, { attributes: true, attributeFilter: ["lang"] });
    check();
})();
