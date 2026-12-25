(() => {
    "use strict";
    const t = (zh, en) => document.documentElement.lang === "en" ? en : zh;
    function ip(row, text) {
        const label = row.querySelector(".ip-result") || document.createElement("span");
        label.className = "ip-result";
        label.textContent = text;
        row.append(label);
        const value = text.match(/(?:\d{1,3}\.){3}\d{1,3}/)?.[0];
        if (!value || !text.includes("为 " + value)) return;
        const copy = document.createElement("button");
        copy.className = "btn btn-sm btn-light border";
        copy.textContent = t("复制新 IP","Copy new IP");
        copy.onclick = async () => {
            try { await navigator.clipboard.writeText(value); copy.textContent = t("已复制","Copied"); }
            catch { window.prompt(t("复制 IP","Copy IP"),value); }
        };
        row.append(copy);
    }

    function rows(card) {
        card.querySelector(".batch-tools").hidden = true;
        card.querySelector(".batch-toggle").disabled = !card.querySelector(".vm-name");
        card.querySelectorAll(".vm-name").forEach(name => {
            const box = document.createElement("input");
            box.type = "checkbox";
            box.className = "form-check-input me-2 batch-check";
            box.setAttribute("aria-label", name.textContent);
            box.hidden = true;
            name.before(box);
        });
    }

    async function power(card, op) {
        if (card.dataset.sending || card.dataset.loading) return;
        const status = card.querySelector(".batch-status");
        const forms = [...card.querySelectorAll(".batch-check:checked")].map(box =>
            box.closest("tr").querySelector('form[action$="/vm/' + op + '"]')).filter(f => f && !f.querySelector("button").disabled);
        if (!forms.length || forms.length > 10) {
            status.textContent = t("请选择 1–10 台状态适用的实例。","Select 1–10 eligible VMs.");
            return;
        }
        const action = op === "start" ? t("启动并恢复计费","Start and resume billing") :
            t("停止并释放，磁盘和 IP 仍可能计费","Deallocate. Disk and IP charges may continue");
        const names = forms.map(f => f.elements.resource_group.value + "/" + f.elements.vm_name.value);
        if (!confirm(card.querySelector("h2").textContent + "\n" + action + "\n" + names.join("\n"))) return;
        card.dataset.sending = "1";
        let sent = 0;
        try {
            for (const form of forms) {
                const data = new FormData(form);
                const mode = document.body.dataset.factor;
                if (document.body.dataset.policy === "strict") {
                    const token = await window.AzureSecurity.promptAuth({
                        action:"vm_power", mode, credential_id:Number(card.dataset.account),
                        subscription_id:card.dataset.subscription, resource:names[sent],
                        params:{operation:"vm_" + op, resource_group:data.get("resource_group"), vm_name:data.get("vm_name")},
                        needPassword:mode === "none", needOtp:mode === "totp"
                    });
                    data.set("grant_token", token);
                }
                const r = await fetch(form.action, {method:"POST",body:data,headers:{
                    Accept:"application/json","X-Fleet-Batch":"1","X-CSRFToken":data.get("csrf_token")
                }});
                const result = await r.json().catch(()=>({}));
                if (!r.ok || !result.ok || !result.operation_id) throw new Error(result.error || t("已暂停，请查看任务日志","Paused. Check the task log."));
                sent++;
                form.closest("tr").querySelector(".batch-check").checked = false;
                status.textContent = t("已提交 ","Queued ") + sent + "/" + forms.length + t(" · 进度见任务日志"," · See task log");
            }
        } catch (e) {
            status.textContent = sent + "/" + forms.length + " · " + e.message;
        } finally { delete card.dataset.sending; }
    }

    function setup(cards) {
        document.querySelectorAll(".ip-result").forEach(el => ip(el.parentElement,el.textContent));
        const sort = () => {
            cards.sort((a,b) => Number(b.dataset.pinned) - Number(a.dataset.pinned));
            cards.forEach(card => card.parentElement.append(card));
        };
        cards.forEach(card => {
            const key = "az100.pref." + card.dataset.subscription;
            let state = {};
            try { state = JSON.parse(localStorage.getItem(key)) || {}; } catch {}
            function draw() {
                card.querySelector(".sub-note").textContent = state.note || "";
                card.dataset.pinned = state.pin ? "1" : "0";
                card.querySelector(".pin-card").textContent = state.pin ? t("取消置顶","Unpin") : t("置顶","Pin");
                card.querySelector(".fold-card").textContent = state.fold ? t("展开","Expand") : t("折叠","Collapse");
                card.querySelectorAll(".fleet-account-body,.fleet-cost-strip").forEach(el=>el.hidden=!!state.fold);
            }
            function save() {
                draw();
                try { localStorage.setItem(key,JSON.stringify(state)); } catch {}
            }
            draw();
            card.querySelector(".edit-note").onclick = () => {
                const value = prompt(t("此浏览器中的备注，请勿输入密钥","Local note. Do not include secrets."),state.note || "");
                if (value !== null) { state.note=value.trim().slice(0,64); save(); }
            };
            card.querySelector(".pin-card").onclick = () => { state.pin=!state.pin; save(); sort(); };
            card.querySelector(".fold-card").onclick = () => { state.fold=!state.fold; save(); };
            card.querySelector(".batch-toggle").onclick = () => {
                const bar = card.querySelector(".batch-tools");
                bar.hidden = !bar.hidden;
                card.querySelectorAll(".batch-check").forEach(box=>{box.hidden=bar.hidden;box.checked=false;});
            };
            card.querySelectorAll("[data-power]").forEach(btn=>btn.onclick=()=>power(card,btn.dataset.power));
        });
        sort();
    }
    window.FleetTools = {setup, rows, ip};
})();
