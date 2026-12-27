document.addEventListener("DOMContentLoaded", function () {
    "use strict";
    const selectEl = document.getElementById("planner-account-select");
    if (!selectEl) return;
    const csrfMeta = document.querySelector('meta[name="csrf-token"]');
    const csrfHeader = csrfMeta ? csrfMeta.getAttribute("content") : "";

    const subscription = () => selectEl.selectedOptions[0]?.dataset.subscription;
    let loadVersion = 0;
    let loadedId = null;
    const status = document.getElementById("p-calibrated-at");
    const saveBtn = document.getElementById("save-plan-btn");
    const planForm = document.getElementById("plan-settings-form");
    const balance = document.getElementById("p-balance");
    const currencyEl = document.getElementById("p-currency");
    const currencyBadgeEl = document.getElementById("p-currency-badge");
    const confirmBalance = document.getElementById("p-confirm-balance");
    const dashboard = document.getElementById("finance-dashboard");
    const CURRENCY_META = {
        USD: { symbol: "$", ip: 0.005, disk: 5.28, fx: 1.0 },
        GBP: { symbol: "£", ip: 0.0038, disk: 4.05, fx: 0.77 },
        EUR: { symbol: "€", ip: 0.0046, disk: 4.85, fx: 0.92 },
        CAD: { symbol: "CA$", ip: 0.0068, disk: 7.20, fx: 1.36 },
        AUD: { symbol: "A$", ip: 0.0075, disk: 8.00, fx: 1.52 },
        JPY: { symbol: "¥", ip: 0.75, disk: 790.0, fx: 150.0 },
        HKD: { symbol: "HK$", ip: 0.039, disk: 41.2, fx: 7.8 },
        SGD: { symbol: "S$", ip: 0.0067, disk: 7.10, fx: 1.35 },
        CNY: { symbol: "¥", ip: 0.036, disk: 38.0, fx: 7.2 }
    };
    let liveFxRates = {};
    let fxSource = "fallback";
    let activeCurrency = "USD";
    let prevFormCurrency = "USD";
    let formFxAnchor = null;
    const fxNoteEl = document.getElementById("p-fx-note");
    const fxFor = code => {
        const c = String(code || "USD").toUpperCase();
        if (Number.isFinite(liveFxRates[c]) && liveFxRates[c] > 0) return liveFxRates[c];
        return (CURRENCY_META[c] && CURRENCY_META[c].fx) || 1.0;
    };
    const symFor = code => {
        const c = String(code || activeCurrency || "USD").toUpperCase();
        return (CURRENCY_META[c] && CURRENCY_META[c].symbol) || (c + " ");
    };
    const money = (n, code) => Number.isFinite(n) ? symFor(code) + n.toFixed(2) : "—";
    const set = (id, text) => { document.getElementById(id).textContent = text; };
    function captureFormFxAnchor() {
        formFxAnchor = {
            curr: currencyEl ? String(currencyEl.value || "USD").toUpperCase() : "USD",
            balance: Number(balance.value || 0),
            reserve: Number(document.getElementById("p-safety-reserve").value ?? 5),
            extra: Number(document.getElementById("p-extra-budget").value || 0),
            ip: Number(document.getElementById("p-ip-rate").value || 0),
            disk: Number(document.getElementById("p-disk-rate").value || 0)
        };
    }
    function syncCurrencyLabels(code) {
        const c = String(code || "USD").toUpperCase();
        activeCurrency = c;
        const sym = symFor(c);
        document.querySelectorAll(".js-curr-sym").forEach(el => { el.textContent = sym; });
        if (currencyBadgeEl) {
            currencyBadgeEl.textContent = c + " (" + sym.trim() + ")";
            currencyBadgeEl.classList.remove("d-none");
            currencyBadgeEl.className = "badge rounded-pill border " + (c === "USD" ? "text-bg-light text-dark" : "text-bg-info text-dark");
        }
    }
    if (currencyEl) {
        currencyEl.addEventListener("change", () => {
            const nextC = String(currencyEl.value || "USD").toUpperCase();
            if (!formFxAnchor) captureFormFxAnchor();
            const anchorC = formFxAnchor.curr;
            const ratio = fxFor(nextC) / Math.max(1e-9, fxFor(anchorC));
            const anchorMeta = CURRENCY_META[anchorC] || CURRENCY_META.USD;
            const nextMeta = CURRENCY_META[nextC] || CURRENCY_META.USD;
            const resInput = document.getElementById("p-safety-reserve");
            const extraInput = document.getElementById("p-extra-budget");
            const ipInput = document.getElementById("p-ip-rate");
            const diskInput = document.getElementById("p-disk-rate");
            if (Number.isFinite(formFxAnchor.balance) && formFxAnchor.balance >= 0) {
                balance.value = (formFxAnchor.balance * ratio).toFixed(2);
                if (nextC !== anchorC) confirmBalance.checked = true;
            }
            if (resInput && Number.isFinite(formFxAnchor.reserve)) {
                resInput.value = (formFxAnchor.reserve * ratio).toFixed(2);
            }
            if (extraInput && Number.isFinite(formFxAnchor.extra)) {
                extraInput.value = formFxAnchor.extra > 0 ? (formFxAnchor.extra * ratio).toFixed(2) : "0";
            }
            if (ipInput) {
                if (CURRENCY_META[nextC] && Math.abs(formFxAnchor.ip - anchorMeta.ip) < 1e-5) {
                    ipInput.value = String(nextMeta.ip);
                } else {
                    ipInput.value = (formFxAnchor.ip * ratio).toFixed(4);
                }
            }
            if (diskInput) {
                if (CURRENCY_META[nextC] && Math.abs(formFxAnchor.disk - anchorMeta.disk) < 0.02) {
                    diskInput.value = String(nextMeta.disk);
                } else {
                    diskInput.value = (formFxAnchor.disk * ratio).toFixed(2);
                }
            }
            if (fxNoteEl) {
                if (nextC === anchorC) {
                    fxNoteEl.classList.add("d-none");
                    fxNoteEl.textContent = "";
                } else {
                    const fxTag = fxSource === "live" ? "实时" : "参考";
                    fxNoteEl.textContent = "已按" + fxTag + "汇率 1 " + anchorC + " ≈ " + ratio.toFixed(4) + " " + nextC +
                        " 换算额度与费用（余额 " + formFxAnchor.balance.toFixed(2) + " " + anchorC + " → " + balance.value + " " + nextC + "），点「保存设置并重算」生效。";
                    fxNoteEl.classList.remove("d-none");
                }
            }
            prevFormCurrency = nextC;
            syncCurrencyLabels(nextC);
        });
    }
    ["p-balance", "p-safety-reserve", "p-extra-budget", "p-ip-rate", "p-disk-rate"].forEach(id => {
        const el = document.getElementById(id);
        if (el) el.addEventListener("input", () => {
            if (id === "p-balance") confirmBalance.checked = true;
            captureFormFxAnchor();
            if (fxNoteEl) { fxNoteEl.classList.add("d-none"); fxNoteEl.textContent = ""; }
        });
    });

    function updateLinks(id) {
        for (const key of ["planner-cost-link", "finance-plan-link", "finance-deploy", "pk-cost-actual-link"]) {
            const link = document.getElementById(key);
            const url = new URL(link.href);
            url.searchParams.set("credential_id", id);
            link.href = url.href;
        }
        const url = new URL(location.href);
        url.searchParams.set("credential_id", id);
        history.replaceState(null, "", url);
    }

    function renderBudget(a, plan, bill) {
        const c = (a && a.currency) || (plan && plan.currency) || "USD";
        syncCurrencyLabels(c);
        set("bill-label", bill && !bill.current_month ? (bill.period || "历史") + " 账单快照" : "本月已出账");
        set("bill-value", bill ? money(bill.month_to_date, bill.currency) + " " + (bill.currency || c) : "暂无数据");
        set("pk-cost-evidence", bill?.evidence ? bill.evidence.summary + " · " + bill.evidence.note : "");
        set("pk-cost-actual-text", bill ? "账单快照 · " + (bill.data_through ? "截至 " + bill.data_through : "日期未返回") + (bill.fetched_at ? " · 查询于 " + bill.fetched_at : "") : "打开实际账单查看可用数据");
        set("pk-remaining", a.balance_confirmed ? money(a.calibrated_balance, c) + (c !== "USD" ? " " + c : "") : "待校准");
        set("pk-calibrated", a.balance_confirmed ? "校准于 " + plan.balance_updated_at : "请同步余额或手动填写");
        set("pk-reset-days", a.reset_date ? a.reset_date + " 到期 · 剩余 " + a.days_until_reset + " 天" : "待设置赠金到期日");
        set("resource-monthly", a.incomplete ? "待核对" : money(a.resource_monthly));
        set("resource-note", a.incomplete ? "资源或价格不完整" : "计算 " + money(a.compute_monthly) + " · 磁盘 " + money(a.disk_monthly) + " · IP " + money(a.ip_monthly));
        const available = a.cycle_available;
        const gap = available != null && available < 0;
        set("cycle-label", gap ? "到期前预算缺口" : "到期前可额外支配");
        set("pk-runway", available == null ? "待核对" : money(Math.abs(available)));
        set("cycle-resources", money(a.cycle_resource_cost));
        set("cycle-extra", money(a.cycle_extra_budget));
        set("cycle-reserve", money(a.safety_reserve));
        const pending = a.incomplete ? "请同步资源，检查缺失的机型单价。" :
            !a.balance_confirmed ? "请先核对赠金余额。本月账单无法反推累计赠金用量。" :
            a.days_until_reset === 0 ? "赠金已到期，请核对续期状态。" :
            !a.days_until_reset ? "请先设置赠金到期日。" :
            a.days_elapsed_since_calibration >= 1 ? "余额超过一天未更新，请重新校准。" :
            "请核对免费权益截止日，或关闭免费抵扣后试算。";
        set("pk-verdict-badge", available == null ? "待核对" : gap ? "预算不足" : "可覆盖");
        set("pk-verdict", available == null ? pending : gap
            ? "按当前配置和预留，需要每月减少约 " + money(-available * 730 / (24 * a.days_until_reset)) + "。"
            : "扣除到期前的资源费和两项预留后，每月还能额外安排约 " + money(a.extra_headroom_monthly) + "。");
        set("pk-depletion", available != null && a.depletion_date ? "预计触及预算线 " + a.depletion_date : "");
        document.getElementById("pk-verdict-box").classList.toggle("shortfall", gap);
    }

    function renderFreeEvidence(a) {
        const strip = document.getElementById("free-evidence-strip");
        const badgeEl = document.getElementById("ev-state-badge");
        const headlineEl = document.getElementById("ev-headline");
        const chipsEl = document.getElementById("ev-chips");
        const portalLink = document.getElementById("ev-portal-link");
        const confirmBtn = document.getElementById("confirm-free-reset-btn");
        if (!strip || !badgeEl || !headlineEl || !chipsEl || !confirmBtn) return;
        const ev = a.free_evidence;
        if (!ev) {
            strip.classList.add("d-none");
            return;
        }
        const subId = subscription();
        if (portalLink && subId) {
            portalLink.href = "https://portal.azure.com/#resource/subscriptions/" + encodeURIComponent(subId) + "/overview";
        }
        chipsEl.replaceChildren();
        const addChip = (text, cls) => {
            const sp = document.createElement("span");
            sp.className = "evidence-chip" + (cls ? (" " + cls) : "");
            sp.textContent = text;
            chipsEl.appendChild(sp);
        };

        if (ev.bill_confirmed_zero) {
            addChip("账单印证：" + (ev.bill_data_through ? ("截至 " + ev.bill_data_through + " ") : "") + "算力 " + symFor() + "0 · 磁盘 " + symFor() + "0", "is-ok");
        } else if (ev.bill_paid_detected) {
            addChip("账单异常：" + (ev.bill_summary || "已产生计算或磁盘费用"), "is-danger");
        } else if (ev.bill_paid_recovered) {
            addChip("已恢复免扣：" + (ev.recovered_since ? (ev.recovered_since + " 起算力/盘为 0") : "近期已恢复仅计网络费"), "is-warn");
        } else if (ev.bill_summary) {
            addChip("账单摘要：" + ev.bill_summary, "");
        } else {
            addChip("账单明细暂无计算/磁盘零费佐证（可先点「实际账单」刷新一次）", "");
        }

        if (ev.credit_effective_date || a.reset_date) {
            const periodTxt = (ev.credit_effective_date || "未知") + " ~ " + (a.reset_date || "未知");
            const grantTag = ev.grant_history_note === "renewed_grant"
                ? ("赠金周期 " + periodTxt + " · 检测到历史续期记录（请核对首年免费是否已到期）")
                : (ev.grant_history_note === "first_grant"
                    ? ("首笔赠金周期 " + periodTxt)
                    : ("赠金周期 " + periodTxt));
            addChip(grantTag, ev.grant_history_note === "renewed_grant" ? "is-warn" : "");
        }

        const stateCfg = {
            bill_paid: { badge: "账单出现扣费", cls: "is-danger", text: "实际账单已扣计算或磁盘费，免费期可能已结束或超额。" },
            bill_recovered: {
                badge: "本月曾扣费 · 已恢复免扣",
                cls: "is-warn",
                text: ev.bill_note || ("本月截至 " + (ev.last_paid_date || "此前") + " 曾扣计算或盘费，但自 " + (ev.recovered_since || "近期") + " 起已恢复仅计网络费（下月 1 日累计重置）。")
            },
            disabled: { badge: "未启用抵扣", cls: "is-muted", text: "当前按全部付费试算。" },
            expired: { badge: "已过截止日", cls: "is-warn", text: "已超过填报的免费截止日 (" + a.free_until_effective + ")，预测已停用抵扣。" },
            confirmed_date: {
                badge: ev.bill_confirmed_zero ? "手动确认日期 · 近期账单零费用" : "已手动确认截止日",
                cls: "is-ok",
                text: "免费截止日已设为 " + a.free_until_effective + (ev.bill_confirmed_zero ? ("，近期真实账单算力与磁盘均为 " + symFor() + "0。") : "。")
            },
            bill_backed: {
                badge: "近期账单零费用 · 待确认截止日",
                cls: "is-warn",
                text: "近期账单未显示算力和磁盘费用。零费用无法证明免费资格或截止日，请到 Azure 核对。"
            },
            unverified: {
                badge: "免费资格待核实",
                cls: "is-warn",
                text: "尚未在门户或账单明细确认免费有效期，建议核对 Azure 订阅概述后填入截止日。"
            }
        }[ev.state] || { badge: "待核实", cls: "is-warn", text: "" };

        badgeEl.className = "evidence-badge " + stateCfg.cls;
        badgeEl.textContent = stateCfg.badge;
        headlineEl.textContent = stateCfg.text;

        const suggest = Boolean(ev.can_suggest_reset_date && a.reset_date);
        document.getElementById("free-expiry-prompt").classList.toggle("d-none", !suggest);
        document.getElementById("free-confirm-message").textContent = "";
        if (suggest) {
            confirmBtn.dataset.resetDate = a.reset_date;
            confirmBtn.textContent = document.documentElement.lang === "en"
                ? "Confirm end date · " + a.reset_date : "确认免费截止日 · " + a.reset_date;
            confirmBtn.classList.remove("d-none");
        } else {
            confirmBtn.classList.add("d-none");
        }
        strip.classList.remove("d-none");
    }

    function fillForm(plan) {
        confirmBalance.checked = false;
        const c = String(plan.currency || "USD").toUpperCase();
        if (currencyEl) {
            if (!Array.from(currencyEl.options).some(o => o.value === c)) {
                const opt = document.createElement("option");
                opt.value = c;
                opt.textContent = c;
                currencyEl.appendChild(opt);
            }
            currencyEl.value = c;
        }
        prevFormCurrency = c;
        syncCurrencyLabels(c);
        document.getElementById("p-rates").value = Object.entries(plan.sku_rate_overrides || {})
            .map(([key, val]) => key + "=" + val).join("\n");
        document.getElementById("p-balance").value = plan.credit_balance ?? 100;
        document.getElementById("p-reset-date").value = plan.reset_date || "";
        status.textContent = plan.balance_confirmed ? "上次校准：" + (plan.balance_updated_at || "--") : "余额尚未核实，请按微软门户校准。";
        document.getElementById("p-free-until").value = plan.free_until || "";
        document.getElementById("p-enable-free").checked = !!plan.enable_free_tier;
        document.getElementById("p-free-hours").value = plan.free_compute_hours ?? 750;
        document.getElementById("p-free-disks").value = plan.free_disks_count ?? 2;
        document.getElementById("p-free-skus").value = plan.free_compute_skus ?? "Standard_B1s,Standard_B2ats_v2,Standard_B2pts_v2";
        document.getElementById("p-ip-rate").value = plan.public_ip_hourly_rate ?? 0.005;
        document.getElementById("p-disk-rate").value = plan.disk_64_monthly_rate ?? 5.28;
        document.getElementById("p-extra-budget").value = plan.extra_monthly_budget ?? 0;
        document.getElementById("p-safety-reserve").value = plan.safety_reserve ?? 5;
        captureFormFxAnchor();
        if (fxNoteEl) { fxNoteEl.classList.add("d-none"); fxNoteEl.textContent = ""; }
    }

    function renderAllowances(a) {
        const list = document.getElementById("allowance-list");
        list.replaceChildren();
        const limit = a.hours_per_sku;
        const entries = Object.entries(a.hours_by_sku || {});
        const hours = n => +n.toFixed(1) + " h";
        if (!entries.length || !(limit > 0)) {
            set("allowance-caption", "当前方案未启用算力抵扣");
            return;
        }
        set("allowance-caption", "按当前状态每月 730 h 估算 · 各机型独立抵扣 " + hours(limit) + " · 非实测用量" +
            (a.incomplete ? " · 资源或价格待核实" : ""));
        for (const [sku, used] of entries) {
            const over = (a.vm_breakdown || []).reduce((sum, vm) =>
                sum + (vm.sku === sku && vm.is_free_sku ? vm.billed_hours || 0 : 0), 0);
            const row = document.createElement("li");
            row.classList.toggle("in-use", used > 0);
            const name = document.createElement("strong");
            name.textContent = sku.replace(/^Standard_/, "");
            const remaining = document.createElement("b");
            remaining.classList.toggle("quota-over", over > 0);
            remaining.textContent = a.incomplete ? "待核对" : over > 0 ? "预计超出 " + hours(over) :
                "预计剩余 " + hours(Math.max(0, limit - used));
            const track = document.createElement("span");
            track.className = "quota-track";
            track.setAttribute("aria-hidden", "true");
            const fill = document.createElement("i");
            fill.style.width = Math.min(100, used / limit * 100) + "%";
            track.append(fill);
            const detail = document.createElement("small");
            detail.textContent = used ? "预计抵扣 " + hours(used) : a.incomplete ? "暂无完整数据" : "预计抵扣 0 h";
            row.append(name, remaining, track, detail);
            list.append(row);
        }
    }

    function renderCurrentMonth(a, bill) {
        const en = document.documentElement.lang === "en";
        const now = new Date(), month = now.toISOString().slice(0,7);
        const end = Date.UTC(now.getUTCFullYear(), now.getUTCMonth()+1,1);
        const expiry = a.free_until_effective ? Date.parse(a.free_until_effective + "T00:00:00Z")+86400000 : end;
        const availableHours = Math.max(0,(Math.min(end,expiry)-now)/3600000);
        const box = document.getElementById("remaining-hours");
        box.replaceChildren();
        const bySku = new Map();
        for (const vm of a.vm_breakdown || []) {
            if (!vm.simulated && vm.is_free_sku && vm.compute_billable)
                bySku.set(vm.sku,(bySku.get(vm.sku)||0)+1);
        }
        if (!bySku.size) box.textContent = en ? "No eligible running sizes in this snapshot." : "当前快照没有参与抵扣的运行机型。";
        for (const [sku,count] of bySku) {
            const key = ["az100.usage",subscription(),month,sku].join(".");
            const row = document.createElement("label");
            row.className = "d-flex flex-wrap align-items-center gap-2 mb-2";
            const input = document.createElement("input"), note = document.createElement("span");
            input.type = "number"; input.min = "0"; input.max = "1000000"; input.step = "any";
            input.className = "form-control form-control-sm w-auto";
            input.placeholder = en ? "Hours used" : "已用小时";
            try { input.value = localStorage.getItem(key) || ""; } catch {}
            function show() {
                if (!input.value || !input.validity.valid) { note.textContent = en ? "Usage unknown" : "用量待填写"; return; }
                const pool = Math.max(0, Number(a.hours_per_sku) - input.valueAsNumber);
                const cover = Math.min(pool, availableHours * count);
                const paid = Math.max(0, (end-now)/3600000 * count - cover);
                note.textContent = en ? "Covered " + cover.toFixed(1) + " h · Billable " + paid.toFixed(1) + " h" :
                    "预计抵扣 " + cover.toFixed(1) + " h · 预计计费 " + paid.toFixed(1) + " h";
            }
            input.oninput = () => { try {localStorage.setItem(key,input.value);} catch {} show(); };
            row.append(sku + " × " + count,input,note);
            box.append(row); show();
        }
        const diff = document.getElementById("bill-difference");
        diff.hidden = true;
        if (!a.incomplete && bill?.currency === a.currency && bill.data_through?.startsWith(month)) {
            const day = Number(bill.data_through.slice(8,10));
            const expected = a.daily_burn * day;
            if (day >= 2 && Math.abs(bill.month_to_date - expected) > Math.max(1,expected*0.25)) {
                diff.hidden = false;
                diff.textContent = (en ? "Billed through " : "账单截至 ") + bill.data_through + " · " + money(bill.month_to_date)
                    + (en ? " vs. current setup projected for that period " : " · 按当前配置回算同期 ") + money(expected)
                    + (en ? ". Check for recent changes, data transfer, idle resources or billing delays." : "。请检查期间配置变化、流量、闲置资源或出账延迟。");
            }
        }
    }

    function renderAnalysis(accountObj) {
        const a = accountObj.analysis;
        renderCurrentMonth(a, accountObj.cost_actual);
        fillForm(accountObj.plan);
        renderBudget(a, accountObj.plan, accountObj.cost_actual);
        renderFreeEvidence(a);
        set("pk-daily", a.incomplete ? "—" : money(a.daily_burn) + "/天");
        set("pk-hourly", a.incomplete ? "仅有部分费用" : symFor() + a.hourly_burn.toFixed(4) + " / 小时");
        set("pk-monthly", a.incomplete ? "—" : money(a.monthly_burn));
        set("pk-fullload", "含 AI / 流量预留 " + money(a.extra_monthly) + "/月");

        const snapshot = accountObj.snapshot || {};
        set("snapshot-time", "本地快照 · VM " + (snapshot.vm_at || "未同步") +
            " · 附属资源 " + (snapshot.inventory_at || "未同步") + (snapshot.expired ? " · 已过期" : ""));
        renderAllowances(a);
        document.getElementById("pk-disk-val").textContent = a.free_disks_used + " / " + a.free_disks_limit + " 盘";
        document.getElementById("pk-ip-sub").textContent = "共 " + a.total_disks_count + " 块盘 · 公网 IP " + a.total_ip_count + " 个";

        if (a.incomplete) {
            set("pk-disk-val", "待核对");
            set("pk-ip-sub", "请同步资源清单");
        }
        const parts = ["ip", "compute", "disk", "extra"].map(key => ({
            el: document.getElementById("part-" + key),
            amount: a[key + "_monthly"]
        }));
        const sum = parts.reduce((total, item) => total + item.amount, 0);
        const paid = parts.filter(item => item.amount > 0);
        const complete = !a.incomplete && Number.isFinite(sum) && Math.abs(sum - a.monthly_burn) < 0.025;
        set("pk-total-tag", complete ? money(a.monthly_burn) : "待核对");
        set("pk-cost-summary", !complete ? "数据不完整，仅列出已知费用" :
            !paid.length ? "当前方案预计无月费" :
            paid.length === 1 ? "全部来自" + paid[0].el.querySelector("dt").textContent :
            "共 " + paid.length + " 项费用，按月费占比显示");
        for (const {el, amount} of parts) {
            el.classList.toggle("has-cost", amount > 0);
            el.querySelector("strong").textContent = !complete && !amount ? "—" : money(amount);
            const pct = sum > 0 ? amount / sum * 100 : 0;
            el.querySelector("small").textContent = !complete || !amount ? "" :
                paid.length === 1 ? "100%" : pct < 0.1 ? "<0.1%" : pct > 99.9 ? ">99.9%" : +pct.toFixed(1) + "%";
        }

        const warns = document.getElementById("pk-warnings");
        warns.replaceChildren();
        if (accountObj.cleanup_impact) {
            const ci = accountObj.cleanup_impact;
            const csym = ci.currency_symbol || symFor();
            const cDiv = document.createElement("div");
            cDiv.className = "alert alert-success py-2 px-3 small mb-0";
            cDiv.textContent = "已核实删改与账单联动（" + (ci.verified_at || "") + "）：" + (ci.summary || "") +
                " · 规划月耗已重算为 " + csym + Number(ci.after_monthly || 0).toFixed(2) + "/月" +
                (Number(ci.saved_monthly || 0) > 0 ? ("（每月省 " + csym + Number(ci.saved_monthly).toFixed(2) + "）") : "") +
                "。微软实际账单约 4–24h 停止累计。";
            warns.appendChild(cDiv);
        }
        if (accountObj.error) {
            const d = document.createElement("div");
            d.className = "alert alert-danger py-2 px-3 small mb-0";
            d.textContent = "云端同步异常：" + accountObj.error;
            warns.appendChild(d);
        }
        if (accountObj.cost_actual && accountObj.cost_actual.currency && a.currency && accountObj.cost_actual.currency !== a.currency) {
            const billCurr = accountObj.cost_actual.currency;
            const mismatchDiv = document.createElement("div");
            mismatchDiv.className = "alert alert-info py-2 px-3 small mb-0 d-flex align-items-center justify-content-between gap-2 flex-wrap";
            const msgSpan = document.createElement("span");
            msgSpan.textContent = (accountObj.plan && accountObj.plan.grant_history_note && a.currency === "USD")
                ? ("检测到微软实际账单为 " + billCurr + "，但教育赠金接口按 USD 返回（$" + Number(a.calibrated_balance || 0).toFixed(2) + "）；仅当门户余额本身是 " + billCurr + " 时才建议直接切换。")
                : ("检测到本订阅微软实际账单币种为 " + billCurr + "，当前规划设置为 " + a.currency + "。");
            const switchBtn = document.createElement("button");
            switchBtn.type = "button";
            switchBtn.className = "btn btn-sm btn-primary text-nowrap";
            switchBtn.textContent = "在上方设置切换为 " + billCurr;
            switchBtn.addEventListener("click", async () => {
                switchBtn.disabled = true;
                const res = await fetch("/account/" + selectEl.value + "/plan", {
                    method: "POST",
                    headers: { "Content-Type": "application/json", "X-CSRFToken": csrfHeader, "X-Expected-Subscription": subscription() },
                    body: JSON.stringify({ currency: billCurr, convert_amounts: true })
                });
                if (res.ok) await loadPlannerData(false);
                else switchBtn.disabled = false;
            });
            mismatchDiv.append(msgSpan, switchBtn);
            warns.appendChild(mismatchDiv);
        }
        (a.warnings || []).forEach(function (w) {
            const d = document.createElement("div");
            const info = /^(免费资格未核实|真实账单|近期账单|余额尚未校准|当前未抵扣免费权益)/.test(w);
            d.className = info ? "monthly-note" : "monthly-note needs-attention";
            const icon = document.createElement("i");
            icon.className = info ? "bi bi-info-circle" : "bi bi-exclamation-triangle";
            icon.setAttribute("aria-hidden", "true");
            d.append(icon, w);
            warns.appendChild(d);
        });

        const tbody = document.getElementById("pk-vm-tbody");
        tbody.replaceChildren();
        if (!a.vm_breakdown || !a.vm_breakdown.length) {
            const emptyTr = document.createElement("tr");
            const emptyTd = document.createElement("td");
            emptyTd.colSpan = 8;
            emptyTd.className = "text-body-secondary small py-3 text-center";
            emptyTd.textContent = a.incomplete ? "实例清单待同步" : "暂无 VM 记录";
            emptyTr.appendChild(emptyTd);
            tbody.appendChild(emptyTr);
        } else {
            a.vm_breakdown.forEach(function (v) {
                const tr = document.createElement("tr");
                const tdName = document.createElement("td");
                tdName.className = "fw-semibold";
                const locSub = document.createElement("div");
                locSub.className = "small text-body-secondary";
                locSub.textContent = v.location || "";
                tdName.append(v.name || "VM", locSub);

                const tdSku = document.createElement("td");
                const codeEl = document.createElement("code");
                codeEl.textContent = v.sku || "";
                tdSku.appendChild(codeEl);

                const tdState = document.createElement("td");
                tdState.textContent = v.power_state || "";

                const tdHours = document.createElement("td");
                tdHours.textContent = v.effective_hours + " h";

                const tdFree = document.createElement("td");
                tdFree.textContent = v.free_hours_covered + " h";

                const tdComp = document.createElement("td");
                const rateSub = document.createElement("span");
                rateSub.className = "small text-body-secondary";
                rateSub.textContent = " (" + (v.rate_source || "") + " " + symFor() + Number(v.hourly_rate || 0).toFixed(4) + "/h)";
                tdComp.append(symFor() + Number(v.monthly_compute_cost || 0).toFixed(2) + "/月", rateSub);

                const tdIp = document.createElement("td");
                tdIp.className = v.ip_count > 0 ? "fw-semibold" : "text-success fw-semibold";
                tdIp.textContent = v.ip_count > 0 ? (symFor() + Number(v.ip_monthly_cost || 0).toFixed(2) + "/月 (" + v.ip_count + "个)") : (symFor() + "0.00 (无收费IP)");

                const tdTot = document.createElement("td");
                tdTot.className = "fw-bold";
                tdTot.textContent = symFor() + Number(v.total_vm_monthly || v.monthly_compute_cost || 0).toFixed(2) + "/月";

                if (v.rate_source === "缺少单价") {
                    tdComp.textContent = "缺少单价";
                    tdTot.textContent = "—";
                }
                tr.append(tdName, tdSku, tdState, tdHours, tdFree, tdComp, tdIp, tdTot);
                tbody.appendChild(tr);
            });
        }

        const ipTbody = document.getElementById("pk-ip-tbody");
        if (ipTbody) {
            ipTbody.replaceChildren();
            const ips = a.ip_breakdown || [];
            if (!ips.length) {
                const tr = document.createElement("tr");
                const td = document.createElement("td");
                td.colSpan = 5;
                td.className = "text-body-secondary small py-3 text-center";
                td.textContent = "暂无公网 IP 记录（未同步存量或纯内网运行）";
                tr.appendChild(td);
                ipTbody.appendChild(tr);
            } else {
                ips.forEach(function (ip) {
                    const tr = document.createElement("tr");
                    const tdName = document.createElement("td");
                    tdName.className = "fw-semibold";
                    const rgSub = document.createElement("div");
                    rgSub.className = "small text-body-secondary";
                    rgSub.textContent = [ip.resource_group, ip.location].filter(Boolean).join(" · ");
                    tdName.append(ip.name || "公网 IP", rgSub);

                    const tdAddr = document.createElement("td");
                    tdAddr.className = "font-monospace small";
                    tdAddr.textContent = ip.address || "—";

                    const tdVer = document.createElement("td");
                    const verBadge = document.createElement("span");
                    const isBasicSku = String(ip.sku || "").toLowerCase() === "basic";
                    verBadge.className = ip.version === "IPv6"
                        ? "badge text-bg-success"
                        : (isBasicSku ? "badge text-bg-warning" : "badge ip-version");
                    verBadge.textContent = ip.version + " · " + (ip.sku || "Standard") + (ip.allocation ? " (" + ip.allocation + ")" : "");
                    tdVer.appendChild(verBadge);

                    const tdAtt = document.createElement("td");
                    tdAtt.className = !ip.attached && ip.version !== "IPv6" ? "text-danger fw-semibold small" : "small text-body-secondary";
                    tdAtt.textContent = ip.billing_note || (ip.attached ? "已绑定实例" : "未绑定（孤儿）");

                    const tdCost = document.createElement("td");
                    tdCost.className = "text-end fw-bold " + (ip.monthly_cost > 0 ? "text-body" : "text-success");
                    tdCost.textContent = symFor() + Number(ip.monthly_cost || 0).toFixed(2) + "/月";

                    tr.append(tdName, tdAddr, tdVer, tdAtt, tdCost);
                    ipTbody.appendChild(tr);
                });
            }
        }

        const diskTbody = document.getElementById("pk-disk-tbody");
        if (diskTbody) {
            diskTbody.replaceChildren();
            const disks = a.disk_breakdown || [];
            if (!disks.length) {
                const tr = document.createElement("tr");
                const td = document.createElement("td");
                td.colSpan = 5;
                td.className = "text-body-secondary small py-3 text-center";
                td.textContent = "暂无托管磁盘记录（可点右上角「同步资源与单价」刷新）";
                tr.appendChild(td);
                diskTbody.appendChild(tr);
            } else {
                disks.forEach(function (d) {
                    const tr = document.createElement("tr");
                    const tdName = document.createElement("td");
                    tdName.className = "fw-semibold";
                    const rgSub = document.createElement("div");
                    rgSub.className = "small text-body-secondary";
                    rgSub.textContent = [d.resource_group, d.location].filter(Boolean).join(" · ");
                    tdName.append(d.name || "磁盘", rgSub);

                    const tdSpec = document.createElement("td");
                    tdSpec.textContent = d.size_gb + " GB · " + (d.disk_type || "Premium_LRS");

                    const tdAtt = document.createElement("td");
                    tdAtt.className = d.attached ? "small text-success" : "small text-danger fw-semibold";
                    tdAtt.textContent = d.attached ? "已挂载实例" : "未挂载（闲置）";

                    const tdNote = document.createElement("td");
                    tdNote.className = "small text-body-secondary";
                    tdNote.textContent = d.billing_note || "";

                    const tdCost = document.createElement("td");
                    tdCost.className = "text-end fw-bold " + (d.monthly_cost > 0 ? "text-warning-emphasis" : "text-success");
                    tdCost.textContent = symFor() + Number(d.monthly_cost || 0).toFixed(2) + "/月";

                    tr.append(tdName, tdSpec, tdAtt, tdNote, tdCost);
                    diskTbody.appendChild(tr);
                });
            }
        }
    }

    function renderGrantCandidates(msg, candidates) {
        const box = document.getElementById("sync-candidates-box");
        const msgEl = document.getElementById("sync-candidates-msg");
        const listEl = document.getElementById("sync-candidates-list");
        if (!box || !msgEl || !listEl) return;
        listEl.replaceChildren();
        if (!Array.isArray(candidates) || !candidates.length) {
            box.classList.add("d-none");
            return;
        }
        msgEl.textContent = msg || "微软返回了多笔教育赠金，请点击采用当前订阅对应的那一笔：";
        candidates.filter(c => Number.isFinite(c.remaining_amount) && c.remaining_amount >= 0 && (!c.subscription_id || c.subscription_id.toLowerCase() === subscription()?.toLowerCase())).forEach(c => {
            const candCurr = String(c.currency || "USD").toUpperCase();
            const candSym = symFor(candCurr);
            const btn = document.createElement("button");
            btn.type = "button";
            btn.className = "btn btn-sm btn-outline-dark bg-white";
            btn.textContent =
                "余 " + candSym + Number(c.remaining_amount || 0).toFixed(2) + " " + candCurr +
                (c.allocated_amount != null ? (" / " + candSym + Number(c.allocated_amount).toFixed(0)) : "") +
                (c.expiration_date ? (" · 到期 " + c.expiration_date) : "") +
                " (" + (c.status || "未知") + ")";
            btn.addEventListener("click", () => {
                if (currencyEl) {
                    if (!Array.from(currencyEl.options).some(o => o.value === candCurr)) {
                        const opt = document.createElement("option");
                        opt.value = candCurr;
                        opt.textContent = candCurr;
                        currencyEl.appendChild(opt);
                    }
                    currencyEl.value = candCurr;
                    currencyEl.dispatchEvent(new Event("change"));
                }
                balance.value = Number(c.remaining_amount || 0).toFixed(2);
                if (c.expiration_date) document.getElementById("p-reset-date").value = c.expiration_date;
                confirmBalance.checked = true;
                box.classList.add("d-none");
                document.getElementById("finance-settings").open = true;
                status.textContent = "请核对订阅、币种和赠金金额后保存。";
            });
            listEl.appendChild(btn);
        });
        box.classList.toggle("d-none", listEl.childElementCount === 0);
    }

    const plannerProgressEl = document.getElementById("planner-sync-progress");

    async function syncCredit(silent) {
        const target = selectEl.value;
        const btn = document.getElementById("sync-credit-btn");
        if (window.AzureSyncProgress) window.AzureSyncProgress.setBusy(btn, true);
        else btn.disabled = true;
        const prog = !silent && window.AzureSyncProgress
            ? window.AzureSyncProgress.start(plannerProgressEl, [
                { at: 0, text: "连接微软 Education Grants / Billing 接口…" },
                { at: 45, text: "核对官方剩余赠金与生效/到期日期…" },
                { at: 80, text: "回写订阅校准记录并重算续航…" }
            ], 6500)
            : null;
        renderGrantCandidates("", []);
        try {
            const res = await fetch("/account/" + selectEl.value + "/sync-credit", {
                method: "POST",
                headers: { "X-CSRFToken": csrfHeader, "X-Expected-Subscription": subscription() }
            });
            const data = await readPanelJson(res);
            if (selectEl.value !== target) return;
            if (data.ok) {
                await loadPlannerData(false);
                if (target !== loadedId) return;
                document.getElementById("p-calibrated-at").textContent = "已同步官方余额：" + (data.message || "");
                if (prog) prog.finish("官方赠金余额已校准", 1600);
            } else {
                if (Array.isArray(data.candidates) && data.candidates.length) {
                    renderGrantCandidates(data.message, data.candidates);
                }
                if (!silent) {
                    document.getElementById("p-calibrated-at").textContent = data.message || "未获取到官方余额";
                }
                if (prog) prog.fail(data.message || "未获取到官方余额");
            }
            return data;
        } catch (err) {
            if (prog) prog.fail(err.message || "同步赠金余额失败");
            throw err;
        } finally {
            if (window.AzureSyncProgress) window.AzureSyncProgress.setBusy(btn, false);
            else btn.disabled = false;
        }
    }

    async function loadPlannerData(forceRefresh) {
        const version = ++loadVersion;
        const target = selectEl.value;
        const refreshBtn = document.getElementById("planner-refresh-btn");
        const url = new URL(selectEl.dataset.plannerUrl, window.location.origin);
        url.searchParams.set("credential_id", target);
        if (forceRefresh) url.searchParams.set("refresh", "1");
        loadedId = null;
        dashboard.hidden = true;
        updateLinks(target);
        saveBtn.disabled = true;
        planForm.inert = true;
        status.textContent = forceRefresh ? "正在同步资源和零售价…" : "正在读取本地快照…";
        if (forceRefresh && window.AzureSyncProgress) window.AzureSyncProgress.setBusy(refreshBtn, true);
        const prog = forceRefresh && window.AzureSyncProgress
            ? window.AzureSyncProgress.start(plannerProgressEl, [
                { at: 0, text: "连接 ARM 拉取现存 VM 与运行状态…" },
                { at: 32, text: "盘点 64G P6 磁盘与公网 IPv4（含 Basic）…" },
                { at: 65, text: "同步各区 Retail 零售价并反检实际账单…" },
                { at: 88, text: "生成逐项费率核对与到期余额推算…" }
            ], 11000)
            : null;
        try {
            const res = await fetch(url, { cache: "no-store" });
            const data = await readPanelJson(res);
            if (version !== loadVersion || target !== selectEl.value) return;
            const acc = data.accounts?.[0];
            if (data.fx && data.fx.rates) {
                liveFxRates = data.fx.rates;
                fxSource = data.fx.source || "fallback";
            }
            if (!res.ok || !acc || String(acc.credential_id) !== target || acc.subscription_id !== subscription()) {
                throw new Error(data.error || "未读取到所选订阅");
            }
            renderAnalysis(acc);
            dashboard.hidden = false;
            loadedId = target;
            planForm.inert = false;
            saveBtn.disabled = false;
            if (prog) prog.finish("资源清单与单价已同步完成", 1500);
        } catch (error) {
            if (prog) prog.fail(error.message || "无法同步资源");
            if (version === loadVersion) status.textContent = "无法读取方案，请刷新。" + error.message;
        } finally {
            if (forceRefresh && window.AzureSyncProgress) window.AzureSyncProgress.setBusy(refreshBtn, false);
        }
    }

    document.getElementById("plan-settings-form").addEventListener("submit", async function (e) {
        e.preventDefault();
        const target = selectEl.value;
        if (loadedId !== target) return;
        const rates = {};
        for (const line of document.getElementById("p-rates").value.split("\n")) {
            if (!line.trim()) continue;
            const match = line.trim().match(/^(Standard_[a-zA-Z0-9_]+)\s*=\s*(\d+(?:\.\d+)?)$/);
            if (!match || !Number.isFinite(Number(match[2])) || Number(match[2]) <= 0) {
                status.textContent = "请核对自定义单价，每行格式为 Standard_机型=单价。";
                return;
            }
            rates[match[1]] = Number(match[2]);
        }
        const btn = saveBtn;
        btn.disabled = true;
        try {
            const payload = {
                ...(confirmBalance.checked ? { credit_balance: Number(balance.value), recalibrate: true } : {}),
                ...(currencyEl ? { currency: currencyEl.value } : {}),
                reset_date: document.getElementById("p-reset-date").value || "",
                free_until: document.getElementById("p-free-until").value,
                enable_free_tier: document.getElementById("p-enable-free").checked,
                free_compute_hours: Number(document.getElementById("p-free-hours").value || 750),
                free_disks_count: Number(document.getElementById("p-free-disks").value || 2),
                free_compute_skus: document.getElementById("p-free-skus").value.trim(),
                public_ip_hourly_rate: Number(document.getElementById("p-ip-rate").value || 0.005),
                disk_64_monthly_rate: Number(document.getElementById("p-disk-rate").value || 5.28),
                extra_monthly_budget: Number(document.getElementById("p-extra-budget").value || 0),
                safety_reserve: Number(document.getElementById("p-safety-reserve").value ?? 5),
                sku_rate_overrides: rates
            };
            const res = await fetch("/account/" + selectEl.value + "/plan", {
                method: "POST",
                headers: { "Content-Type": "application/json", "X-CSRFToken": csrfHeader, "X-Expected-Subscription": subscription() },
                body: JSON.stringify(payload)
            });
            if (selectEl.value !== target) return;
            if (res.ok) await loadPlannerData(false);
            else status.textContent = (await readPanelJson(res)).error || "保存失败";
        } finally {
            btn.disabled = loadedId !== selectEl.value;
        }
    });

    const confirmFreeResetBtn = document.getElementById("confirm-free-reset-btn");
    document.getElementById("edit-free-expiry")?.addEventListener("click", () => {
        document.getElementById("finance-settings").open = true;
        const input = document.getElementById("p-free-until");
        input.focus();
        input.scrollIntoView({block: "center"});
    });
    if (confirmFreeResetBtn) {
        confirmFreeResetBtn.addEventListener("click", async function () {
            const target = selectEl.value;
            const dateVal = confirmFreeResetBtn.dataset.resetDate;
            if (!dateVal || loadedId !== target) return;
            confirmFreeResetBtn.disabled = true;
            try {
                const res = await fetch("/account/" + target + "/plan", {
                    method: "POST",
                    headers: { "Content-Type": "application/json", "X-CSRFToken": csrfHeader, "X-Expected-Subscription": subscription() },
                    body: JSON.stringify({ free_until: dateVal, enable_free_tier: true })
                });
                if (selectEl.value !== target) return;
                if (res.ok) await loadPlannerData(false);
                else document.getElementById("free-confirm-message").textContent = (await readPanelJson(res)).error || "确认失败";
            } catch {
                if (selectEl.value === target) document.getElementById("free-confirm-message").textContent = "保存失败，请稍后重试。";
            } finally {
                confirmFreeResetBtn.disabled = false;
            }
        });
    }

    document.getElementById("sync-credit-btn").addEventListener("click", function () {
        syncCredit(false);
    });

    document.getElementById("planner-refresh-btn").addEventListener("click", function () { loadPlannerData(true); });
    selectEl.addEventListener("change", function () {
        renderGrantCandidates("", []);
        planForm.reset();
        if (window.location.hash === "#finance-settings") {
        const settingsEl = document.getElementById("finance-settings");
        if (settingsEl) settingsEl.open = true;
    }
    loadPlannerData(false);
    });
    if (window.location.hash === "#finance-settings") {
        const settingsEl = document.getElementById("finance-settings");
        if (settingsEl) settingsEl.open = true;
    }
    loadPlannerData(false);
});
