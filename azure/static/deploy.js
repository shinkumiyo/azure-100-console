document.addEventListener("DOMContentLoaded", function () {
    "use strict";
    const accSelect = document.getElementById("deploy-account-select");
    if (accSelect) {
        try {
            const formEl = document.getElementById("create-vm-form");
            if (formEl && formEl.dataset.credentialId) {
                localStorage.setItem("azmgr:last_deploy_cred_id", formEl.dataset.credentialId);
            }
        } catch {}
        accSelect.addEventListener("change", function () {
            try {
                const m = /\/account\/(\d+)\//.exec(accSelect.value);
                if (m) localStorage.setItem("azmgr:last_deploy_cred_id", m[1]);
            } catch {}
            window.location.href = accSelect.value;
        });
    }

    const form = document.getElementById("create-vm-form");
    if (!form) return;
    const csrfMeta = document.querySelector('meta[name="csrf-token"]');
    const csrfHeader = csrfMeta ? csrfMeta.getAttribute("content") : "";
    const locEl = document.getElementById("vm-location");
    const sizeHiddenEl = document.getElementById("vm-size-value");
    const otherSizeEl = document.getElementById("vm-other-size");
    const archInput = document.getElementById("vm-sku-arch");
    const osEl = document.getElementById("vm-os");
    const countEl = document.getElementById("vm-count");
    const diskEl = document.getElementById("vm-disk");
    const diskTypeEl = document.getElementById("vm-disk-type");
    const diskWarnEl = document.getElementById("disk-paid-warning");
    const diskAlertEl = document.getElementById("disk-paid-alert");
    const ipEl = document.getElementById("vm-with-public-ip");
    const ipv6El = document.getElementById("vm-with-ipv6");
    const ipBadgeEl = document.getElementById("ip-guard-badge");
    const spotEl = document.getElementById("vm-use-spot");
    const checkBtn = document.getElementById("check-region-btn");
    const statusEl = document.getElementById("region-check-status");
    const quotasEl = document.getElementById("region-quotas");
    const freeCardsEl = document.getElementById("region-sku-cards");
    const spotCardsEl = document.getElementById("spot-bargain-cards");
    const otherCardsEl = document.getElementById("other-sku-cards");
    const spotSearchEl = document.getElementById("spot-sku-search");
    const otherSearchEl = document.getElementById("other-sku-search");
    const osDiskHintEl = document.getElementById("os-disk-hint");
    const coreBudgetEl = document.getElementById("core-budget-guard");
    const previewEl = document.getElementById("create-vm-preview-text");

    let currentMode = spotEl.checked ? "spot" : "free";
    let spotSeriesFilter = "ALL";
    let otherSeriesFilter = "ALL";
    let cachedSpotList = [];
    let cachedOtherList = [];
    let lastCuratedSkus = [];
    let userPickedSku = false;
    let regionCoresRemaining = null;
    let skuMetaByName = {};
    let regionBudget = null;
    let didInitialInventorySync = false;

    let checkedRegion = "";
    let otherSpot = false;
    let lastChimeSig = "";
    const quoteHeadEl = document.querySelector("#create-vm-cost-preview .quote-head");
    const coinChipEl = document.getElementById("bank-chip-mark");
    const coinLayers = document.getElementById("coin-layers");
    const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
    const bankBalBeforeEl = document.getElementById("bank-bal-before");
    const bankDeductEl = document.getElementById("bank-deduct");
    const bankBalAfterEl = document.getElementById("bank-bal-after");
    const vaultMeterRemainEl = document.getElementById("vault-meter-remain");
    const vaultMeterDeductEl = document.getElementById("vault-meter-deduct");
    const cardValidThruEl = document.getElementById("card-valid-thru");
    const cardValidThruBoxEl = document.getElementById("card-valid-thru-box");
    const soundToggleBtn = document.getElementById("quote-sound-toggle");
    const soundIconEl = document.getElementById("quote-sound-icon");
    const auditListEl = document.getElementById("quote-audit-list");
    const quotePreviewBox = document.getElementById("create-vm-cost-preview");
    const customCoinUrl = quotePreviewBox ? (quotePreviewBox.dataset.coinAudioUrl || "") : "";
    const cardCurrencyEngravingEl = document.getElementById("card-currency-engraving");
    const DEPLOY_CURR_SYMS = {
        USD: "$", GBP: "£", EUR: "€", CAD: "CA$", AUD: "A$", JPY: "¥", HKD: "HK$", SGD: "S$", CNY: "¥"
    };
    let activeCurrency = (quotePreviewBox && quotePreviewBox.dataset.currency) || "USD";
    function cSym(code) {
        const c = String(code || activeCurrency || "USD").toUpperCase();
        return DEPLOY_CURR_SYMS[c] || (c + " ");
    }
    function setActiveCurrency(code) {
        const c = String(code || "USD").toUpperCase();
        activeCurrency = c;
        if (quotePreviewBox) {
            quotePreviewBox.dataset.currency = c;
            quotePreviewBox.dataset.currencySymbol = cSym(c);
        }
        if (cardCurrencyEngravingEl) {
            cardCurrencyEngravingEl.textContent = "STUDENT · " + c;
        }
    }
    const coinAudio = window.AzureCoinSound;
    if (coinAudio) coinAudio.init(customCoinUrl);

    function syncSoundBtn() {
        if (!soundToggleBtn || !soundIconEl) return;
        const on = coinAudio ? coinAudio.isEnabled() : false;
        soundIconEl.className = on ? "bi bi-volume-up-fill" : "bi bi-volume-mute-fill";
        soundToggleBtn.setAttribute("aria-pressed", on ? "true" : "false");
    }
    syncSoundBtn();

    function playCoinChime() {
        if (coinAudio) {
            coinAudio.play(coinChipEl);
        }
    }

    if (soundToggleBtn) {
        soundToggleBtn.addEventListener("click", function () {
            if (!coinAudio) return;
            const on = coinAudio.toggle();
            syncSoundBtn();
            if (on) {
                if (receiptDrawerEl && !receiptDrawerEl.classList.contains("d-none")) {
                    playPrintFinishSound();
                } else {
                    playCoinChime();
                }
            }
        });
    }

    function getCardBudgetState(monthlyCompute, count) {
        if (!regionBudget || typeof regionBudget.estimated_remaining !== "number") return null;
        const ipExtra = (ipEl && ipEl.checked) ? (Number(regionBudget.ip_monthly_each || 3.65) * count) : 0;
        const monthlyTotal = Number(monthlyCompute || 0) * count + ipExtra;
        const rem = Number(regionBudget.estimated_remaining || 0);
        const spendable = Number(regionBudget.spendable_after_reserve ?? rem);
        const baseMonthly = Number(regionBudget.baseline_monthly || 0);
        const daysReset = regionBudget.days_until_reset;
        if (monthlyTotal > 0 && monthlyTotal > rem) {
            const daysLeft = Math.max(1, Math.round((rem / ((monthlyTotal + baseMonthly) / 30.4167))));
            return { level: "danger", monthlyTotal, rem, daysLeft };
        }
        if (daysReset && (monthlyTotal + baseMonthly) * (daysReset / 30.4167) > spendable) {
            const daysLeft = Math.max(1, Math.round((rem / (Math.max(0.01, monthlyTotal + baseMonthly) / 30.4167))));
            return { level: "tight", monthlyTotal, rem, daysLeft };
        }
        return { level: "safe", monthlyTotal, rem };
    }

    function updateCoreQuotaGuard() {
        const skuName = sizeHiddenEl.value;
        const count = Number(countEl.value || 1);
        const meta = skuMetaByName[skuName];
        if (!coreBudgetEl || !meta || !meta.vcpus) {
            if (coreBudgetEl) coreBudgetEl.classList.add("d-none");
            return false;
        }
        const needCores = meta.vcpus * count;
        const famRem = meta.family_remaining;
        let effectiveMax = null;
        if (regionCoresRemaining !== null && famRem !== null && famRem !== undefined) {
            effectiveMax = Math.min(regionCoresRemaining, famRem);
        } else if (regionCoresRemaining !== null) {
            effectiveMax = regionCoresRemaining;
        } else if (famRem !== null && famRem !== undefined) {
            effectiveMax = famRem;
        }
        if (effectiveMax !== null && needCores > effectiveMax) {
            coreBudgetEl.classList.remove("d-none");
            coreBudgetEl.className = "small rounded-3 px-2 py-2 mb-2 bg-danger-subtle text-danger-emphasis fw-semibold";
            coreBudgetEl.textContent = "核心配额不足：本次需 " + needCores + " 核（" + count + " 台 × " + meta.vcpus + "C），但可用配额仅剩 " + effectiveMax + " 核，请减少台数或换小核数机型。";
            return true;
        }
        coreBudgetEl.classList.add("d-none");
        return false;
    }

    function updateWarningsAndBadges() {
        const isFreeDisk = diskTypeEl.value === "Premium_LRS" && Number(diskEl.value) === 64;
        if (!isFreeDisk && diskAlertEl) {
            diskAlertEl.className = "alert alert-warning small py-2 mb-0";
            diskAlertEl.textContent = "此磁盘类型或容量不在学生 2 块 64G P6 免费额度内，预计按月计费。";
        }
        diskWarnEl.classList.toggle("d-none", isFreeDisk);
        if (osDiskHintEl) {
            const curOpt = osEl.options[osEl.selectedIndex];
            const minDisk = curOpt && curOpt.dataset ? Number(curOpt.dataset.minDisk || 0) : 0;
            const diskGb = Number(diskEl.value || 64);
            if (minDisk > diskGb) {
                osDiskHintEl.textContent = "该完整版 Windows 镜像通常要求至少 " + minDisk + " GB 系统盘，建议将系统盘调为 " + minDisk + " GB 或改选精简盘。";
                osDiskHintEl.classList.remove("d-none");
            } else {
                osDiskHintEl.classList.add("d-none");
            }
        }
        if (ipEl.checked) {
            ipBadgeEl.className = "badge text-bg-warning text-dark";
            ipBadgeEl.textContent = "IPv4 按保留时长计费";
        } else if (ipv6El && ipv6El.checked) {
            ipBadgeEl.className = "badge text-bg-success";
            ipBadgeEl.textContent = "仅公网 IPv6 · 未配置显式 IPv4 出口";
        } else {
            ipBadgeEl.className = "badge text-bg-secondary";
            ipBadgeEl.textContent = "无公网 IP · 需另配远程访问和出站路径";
        }
    }

    let currentOsFamily = (osEl.options[osEl.selectedIndex] && osEl.options[osEl.selectedIndex].dataset.family) || "linux";
    const archBadgeEl = document.getElementById("vm-arch-badge");
    const winFamilyBtn = document.getElementById("os-family-win-btn");
    const selectedByMode = {
        free: sizeHiddenEl.value || "Standard_B2ats_v2",
        spot: "",
        other: otherSizeEl.value || "Standard_B2ats_v2",
    };

    function applyOsFamilyFilter(family, preferArch) {
        const targetArch = preferArch || archInput.value || "x64";
        // Windows Server images here are x64-only; block selecting Windows on arm64 SKUs
        if (targetArch === "arm64" && family === "windows") {
            family = "linux";
        }
        currentOsFamily = family;
        if (archBadgeEl) {
            archBadgeEl.textContent = "已按当前机型锁定 " + targetArch + " 镜像";
        }
        if (winFamilyBtn) {
            const winUnsupported = targetArch === "arm64";
            winFamilyBtn.disabled = winUnsupported;
            winFamilyBtn.title = winUnsupported ? "ARM64 机型不支持 Windows 镜像" : "";
        }
        document.querySelectorAll(".os-family-btn").forEach(btn => {
            const active = btn.dataset.family === family;
            btn.className = "btn os-family-btn py-0 px-2 " + (active ? "btn-primary" : "btn-outline-secondary");
        });

        let matched = null;
        for (const opt of osEl.options) {
            // Strictly enforce BOTH family AND CPU architecture match
            const belongs = opt.dataset.family === family && opt.dataset.arch === targetArch;
            opt.hidden = !belongs;
            opt.disabled = !belongs;
            if (belongs && !matched) matched = opt;
        }
        const curOpt = osEl.options[osEl.selectedIndex];
        if (!curOpt || curOpt.dataset.family !== family || curOpt.dataset.arch !== targetArch) {
            if (matched) osEl.value = matched.value;
        }
        const linuxGrp = document.getElementById("os-group-linux");
        const winGrp = document.getElementById("os-group-windows");
        if (linuxGrp) linuxGrp.hidden = family !== "linux";
        if (winGrp) winGrp.hidden = family !== "windows";
    }

    function syncArchAndImages(arch) {
        if (arch) archInput.value = arch;
        applyOsFamilyFilter(currentOsFamily, archInput.value || "x64");
    }

    function setActiveMode(mode) {
        currentMode = mode;
        document.querySelectorAll(".deploy-mode-tab").forEach(btn => {
            const active = btn.dataset.mode === mode;
            btn.className = "btn deploy-mode-tab " + (active ? "btn-primary" : "btn-outline-secondary");
        });
        document.getElementById("mode-panel-free").classList.toggle("d-none", mode !== "free");
        document.getElementById("mode-panel-spot").classList.toggle("d-none", mode !== "spot");
        document.getElementById("mode-panel-other").classList.toggle("d-none", mode !== "other");

        if (mode === "free") {
            spotEl.checked = false;
            const target = freeCardsEl.querySelector('.sku-card[data-sku="' + selectedByMode.free + '"]:not(.is-unavailable)')
                || freeCardsEl.querySelector(".sku-card:not(.is-unavailable)")
                || freeCardsEl.querySelector(".sku-card");
            selectSkuCard(target);
        } else if (mode === "spot") {
            spotEl.checked = true;
            const target = (selectedByMode.spot && spotCardsEl.querySelector('.sku-card[data-sku="' + selectedByMode.spot + '"]'))
                || spotCardsEl.querySelector(".sku-card");
            if (target) {
                selectSkuCard(target);
            } else {
                sizeHiddenEl.value = "";
            }
        } else if (mode === "other") {
            spotEl.checked = otherSpot;
            renderOtherCards();
            const target = (selectedByMode.other && otherCardsEl.querySelector('.sku-card[data-sku="' + selectedByMode.other + '"]'))
                || otherCardsEl.querySelector(".sku-card");
            if (target) {
                selectSkuCard(target);
            } else {
                sizeHiddenEl.value = "";
                if (!otherSizeEl.value) return updatePreview();
                selectedByMode.other = otherSizeEl.value;
                sizeHiddenEl.value = otherSizeEl.value;
                const opt = otherSizeEl.options[otherSizeEl.selectedIndex];
                syncArchAndImages(opt && opt.dataset ? opt.dataset.arch : "x64");
            }
        }
        updatePreview();
    }

    function selectSkuCard(card, opts) {
        if (!card || card.disabled) { sizeHiddenEl.value = ""; return; }
        if (!opts || !opts.auto) userPickedSku = true;
        const sku = card.dataset.sku;
        const mode = card.dataset.mode || currentMode;
        const arch = card.dataset.arch || "x64";
        sizeHiddenEl.value = sku;
        if (mode === "free") selectedByMode.free = sku;
        if (mode === "spot") selectedByMode.spot = sku;
        if (mode === "other") {
            selectedByMode.other = sku;
            if (otherSizeEl) otherSizeEl.value = sku;
        }
        if (mode === "spot") {
            spotEl.checked = true;
        } else if (mode === "free") {
            spotEl.checked = false;
        }
        document.querySelectorAll("#region-sku-cards .sku-card, #spot-bargain-cards .sku-card, #other-sku-cards .sku-card")
            .forEach(c => c.classList.toggle("is-selected", c.dataset.sku === sku && c.dataset.mode === mode));
        syncArchAndImages(arch);
        updatePreview();
    }

    function renderExistingVmsPanel(budget) {
        const listEl = document.getElementById("existing-vms-list");
        const countBadgeEl = document.getElementById("existing-vms-count");
        const disksBadgeEl = document.getElementById("existing-disks-badge");
        const ipsBadgeEl = document.getElementById("existing-ips-badge");
        const syncStatusEl = document.getElementById("existing-vms-sync-status");
        if (!listEl || !budget) return;
        const vms = Array.isArray(budget.existing_vms) ? budget.existing_vms : null;
        const unknown = budget.inventory_complete === false;
        if (countBadgeEl && vms) countBadgeEl.textContent = unknown && !vms.length ? "—" : String(vms.length);
        if (disksBadgeEl && budget.free_disks_limit != null) {
            const used = budget.free_disks_used != null
                ? Number(budget.free_disks_used)
                : Math.max(0, Number(budget.free_disks_limit) - Number(budget.free_disks_left ?? budget.free_disks_limit));
            disksBadgeEl.textContent = "P6 免费盘 " + used + "/" + budget.free_disks_limit;
        }
        if (ipsBadgeEl && budget.total_ip_count != null) {
            ipsBadgeEl.textContent = "公网 IPv4 " + budget.total_ip_count + " 个";
        }
        if (unknown) {
            if (disksBadgeEl) disksBadgeEl.textContent = "P6 免费盘 待核实";
            if (ipsBadgeEl) ipsBadgeEl.textContent = "公网 IPv4 待核实";
        }
        if (!vms) return;
        listEl.replaceChildren();
        let hasBrokenSku = false;
        if (!vms.length) {
            const emptySpan = document.createElement("span");
            emptySpan.className = "small text-body-secondary";
            emptySpan.textContent = budget.inventory_complete === false
                ? "现存资源尚未完全同步，可点击右侧「同步现存实例」获取准确占用。"
                : "本订阅当前暂无已创建的 VM。";
            listEl.appendChild(emptySpan);
        } else {
            vms.forEach(v => {
                if (!v.sku || v.sku === "-") hasBrokenSku = true;
                const chip = document.createElement("span");
                chip.className = "existing-vm-chip" + ((!v.sku || v.sku === "-") ? " is-warn" : "");
                const strong = document.createElement("strong");
                strong.textContent = v.name || "VM";
                const locSpan = document.createElement("span");
                locSpan.textContent = " · " + (v.location || "-");
                const skuSpan = document.createElement("span");
                skuSpan.textContent = " · " + String(v.sku || "-").replace("Standard_", "");
                const stateSpan = document.createElement("span");
                stateSpan.textContent = " · " + (v.power_state || "未知");
                chip.append(strong, locSpan, skuSpan, stateSpan);
                if (Number(v.free_hours_covered || 0) > 0) {
                    const freeSpan = document.createElement("span");
                    freeSpan.className = "text-success";
                    freeSpan.textContent = " · 已抵扣 " + Math.round(v.free_hours_covered) + "h";
                    chip.appendChild(freeSpan);
                } else if (Number(v.monthly_compute_cost || 0) > 0) {
                    const compSpan = document.createElement("span");
                    compSpan.className = "text-danger";
                    compSpan.textContent = " · 算力 " + cSym() + Number(v.monthly_compute_cost).toFixed(2) + "/月";
                    chip.appendChild(compSpan);
                }
                if (Number(v.ip_count || 0) > 0) {
                    const ipSpan = document.createElement("span");
                    ipSpan.className = "text-warning-emphasis";
                    ipSpan.textContent = " · IP " + cSym() + Number(v.ip_monthly_cost || 0).toFixed(2) + "/月";
                    chip.appendChild(ipSpan);
                }
                listEl.appendChild(chip);
            });
            const hoursBySku = budget.hours_by_sku || {};
            const hoursPerSku = Number(budget.hours_per_sku ?? 750);
            const occupied = Object.entries(hoursBySku).filter(([, used]) => Number(used) > 0).map(([sku, used]) => {
                const rem = Math.max(0, Math.floor(hoursPerSku - Number(used)));
                return sku.replace("Standard_", "") + " 余 " + rem + "h";
            });
            if (occupied.length) {
                const hint = document.createElement("div");
                hint.className = "small text-body-secondary w-100 mt-1";
                const spare = Object.entries(hoursBySku).filter(([, used]) => hoursPerSku - Number(used) >= 730).map(([sku]) => sku.replace("Standard_", ""));
                hint.textContent = "免费池状态：" + occupied.join(" · ") + (spare.length ? ("；建议优先选择仍有足额免算力池的 " + spare.join(" / ")) : "；当前学生免费算力池已占满，新开建议选 Spot");
                listEl.appendChild(hint);
            }
        }
        if (syncStatusEl && !syncStatusEl.dataset.manualMsg) {
            syncStatusEl.textContent = hasBrokenSku
                ? "检测到旧缓存缺少机型规格，建议点右侧「同步现存实例」"
                : "";
        }
    }

    function renderFreeCards(curatedSkus) {
        if (!freeCardsEl || !Array.isArray(curatedSkus)) return;
        freeCardsEl.replaceChildren();
        const hoursBySku = (regionBudget && regionBudget.hours_by_sku) ? regionBudget.hours_by_sku : {};
        const hoursPerSku = Number(regionBudget?.hours_per_sku ?? 750);
        curatedSkus.forEach(function (sku) {
            const btn = document.createElement("button");
            btn.type = "button";
            const usedH = Number(hoursBySku[sku.name] || 0);
            const remH = sku.free_eligible ? Math.max(0, Math.floor(hoursPerSku - usedH)) : 0;
            btn.className = "sku-card" + (currentMode === "free" && sizeHiddenEl.value === sku.name ? " is-selected" : "") + (!sku.available ? " is-unavailable" : "");
            btn.disabled = !sku.available;
            btn.dataset.sku = sku.name;
            btn.dataset.arch = sku.arch;
            btn.dataset.mode = "free";
            btn.dataset.remHours = String(remH);
            let availBadge = "";
            const isExhausted = sku.free_eligible && remH < 730 * Number(countEl.value || 1);
            if (!sku.available) {
                availBadge = '<span class="badge text-bg-danger">' + sku.reason + '</span>';
            } else if (sku.stock_missed) {
                availBadge = '<span class="badge text-bg-warning text-dark" title="' + (sku.stock_miss_note || "近期实测机房无余量") + '">近期实测缺货</span>';
            } else if (isExhausted) {
                availBadge = '<span class="badge text-bg-warning text-dark">同款已占 · 不足整月</span>';
            } else {
                availBadge = '<span class="badge text-bg-success" title="代表账号配额与策略放行（未含机房实时余量）">' + (sku.free_eligible ? '可开 · 预计免计算费' : '可开') + '</span>';
            }
            const s = cSym();
            const rateTag = sku.free_eligible
                ? (isExhausted
                    ? '<span class="badge text-bg-light border text-dark">池余 ' + remH + 'h</span> <span class="small text-body-secondary">按需约 ' + s + sku.monthly_rate.toFixed(2) + '/月</span>'
                    : '<span class="badge text-bg-light border text-dark">方案剩余 ' + remH + 'h</span> <span class="small text-body-secondary">超额约 ' + s + sku.monthly_rate.toFixed(2) + '/月</span>')
                : '<span class="badge text-bg-info text-dark">按需 ' + s + sku.monthly_rate.toFixed(2) + '/月</span>';
            btn.innerHTML =
                '<div class="d-flex justify-content-between align-items-center gap-1">' +
                '<strong class="small">' + sku.name.replace("Standard_", "") + '</strong>' + availBadge +
                '</div>' +
                '<div class="mt-1 d-flex flex-wrap align-items-center gap-1">' + rateTag + '</div>' +
                '<div class="small text-body-secondary mt-1">' + sku.vcpus + 'C ' + sku.memory_gb + 'G · ' + sku.arch + '</div>';
            freeCardsEl.appendChild(btn);
        });
        bindCardClicks();
    }

    function bindCardClicks() {
        document.querySelectorAll("#region-sku-cards .sku-card, #spot-bargain-cards .sku-card, #other-sku-cards .sku-card").forEach(card => {
            if (card.dataset.boundClick) return;
            card.dataset.boundClick = "1";
            card.addEventListener("click", function () { selectSkuCard(card); });
        });
    }

    function matchesSeriesFilter(item, seriesFilter, query) {
        if (seriesFilter === "ARM64") {
            if (item.arch !== "arm64") return false;
        } else if (seriesFilter !== "ALL") {
            if ((item.series || "") !== seriesFilter) return false;
        }
        if (query) {
            const hay = (item.name + " " + item.vcpus + "c " + item.memory_gb + "g " + item.arch).toLowerCase();
            if (!hay.includes(query)) return false;
        }
        return true;
    }

    function renderSpotCards() {
        spotCardsEl.replaceChildren();
        const query = (spotSearchEl ? spotSearchEl.value : "").trim().toLowerCase();
        const list = cachedSpotList.filter(s => matchesSeriesFilter(s, spotSeriesFilter, query));
        if (!list.length) {
            spotCardsEl.innerHTML = '<div class="small text-body-secondary">当前筛选下暂无 Spot 机型，可点「全部」或切换其他允许区域查看。</div>';
            return;
        }
        const count = Number(countEl.value || 1);
        const seriesLabels = { D: "D 通用", B: "B 突发", E: "E 大内存", F: "F 计算", A: "A 基础", L: "L 存储", N: "N GPU" };
        list.forEach(function (s) {
            const btn = document.createElement("button");
            btn.type = "button";
            const need = s.vcpus * count;
            const famMax = (s.family_remaining !== null && s.family_remaining !== undefined) ? s.family_remaining : null;
            const regMax = regionCoresRemaining;
            const cap = (regMax !== null && famMax !== null) ? Math.min(regMax, famMax) : (regMax !== null ? regMax : famMax);
            const overQuota = cap !== null && need > cap;
            const bState = (!overQuota && s.spot_monthly) ? getCardBudgetState(s.spot_monthly, count) : null;
            const isOverBudget = bState && bState.level === "danger";
            btn.className = "sku-card" + (currentMode === "spot" && sizeHiddenEl.value === s.name ? " is-selected" : "") + (overQuota ? " is-unavailable" : "") + (isOverBudget ? " is-over-budget" : "");
            btn.dataset.sku = s.name;
            btn.dataset.arch = s.arch;
            btn.dataset.mode = "spot";
            const sTag = seriesLabels[s.series] || ((s.series || "其他") + " 系");
            const sym = cSym();
            const spotBadge = isOverBudget
                ? '<span class="badge text-bg-danger"><i class="bi bi-exclamation-octagon-fill me-1"></i>Spot ' + sym + s.spot_monthly.toFixed(2) + '/月</span>'
                : (s.stock_missed
                    ? '<span class="badge text-bg-warning text-dark" title="' + (s.stock_miss_note || "") + '">近期缺货 · Spot ' + sym + s.spot_monthly.toFixed(2) + '</span>'
                    : '<span class="badge text-bg-primary">Spot ' + sym + s.spot_monthly.toFixed(2) + '/月</span>');
            const compareLine = overQuota
                ? ('<span class="text-danger fw-semibold">' + count + ' 台需 ' + need + ' 核，超出剩余配额（' + cap + ' 核）</span>')
                : (isOverBudget
                    ? ('<span class="text-danger fw-semibold"><i class="bi bi-exclamation-triangle-fill me-1"></i>单月即超剩余 ' + sym + bState.rem.toFixed(2) + '（约 ' + bState.daysLeft + ' 天耗尽）</span>')
                    : (bState && bState.level === "tight"
                        ? ('<span class="text-warning-emphasis">约撑 ' + bState.daysLeft + ' 天 · 撑不到重置日</span>')
                        : (s.payg_monthly
                            ? ('按需约 ' + sym + s.payg_monthly.toFixed(2) + '/月' + (s.discount_pct ? (' · 省 ' + s.discount_pct + '%') : ''))
                            : (sym + s.spot_hourly.toFixed(4) + '/h'))));
            btn.innerHTML =
                '<div class="d-flex justify-content-between align-items-center gap-1">' +
                '<strong class="small">' + (isOverBudget ? '<i class="bi bi-exclamation-circle-fill text-danger me-1"></i>' : '') + s.name.replace("Standard_", "") + '</strong>' +
                spotBadge +
                '</div>' +
                '<div class="small text-body-secondary mt-1">' + s.vcpus + 'C ' + s.memory_gb + 'G · ' + s.arch + ' · ' + sTag + '</div>' +
                '<div class="small text-muted mt-1">' + compareLine + '</div>';
            spotCardsEl.appendChild(btn);
        });
        bindCardClicks();
    }

    function renderOtherCards() {
        otherCardsEl.replaceChildren();
        const query = (otherSearchEl ? otherSearchEl.value : "").trim().toLowerCase();
        const list = cachedOtherList.filter(s => matchesSeriesFilter(s, otherSeriesFilter, query));
        if (!list.length) {
            otherCardsEl.innerHTML = '<div class="small text-body-secondary">当前筛选下暂无匹配机型，可点「全部」浏览全部系列。</div>';
            return;
        }
        const count = Number(countEl.value || 1);
        const seriesLabels = { D: "D 通用", B: "B 突发", E: "E 大内存", F: "F 计算", A: "A 基础", L: "L 存储", N: "N GPU" };
        list.forEach(function (s) {
            const btn = document.createElement("button");
            btn.type = "button";
            const need = s.vcpus * count;
            const famMax = (s.family_remaining !== null && s.family_remaining !== undefined) ? s.family_remaining : null;
            const regMax = regionCoresRemaining;
            const cap = (regMax !== null && famMax !== null) ? Math.min(regMax, famMax) : (regMax !== null ? regMax : famMax);
            const overQuota = cap !== null && need > cap;
            const refMonthly = otherSpot && s.spot_monthly ? s.spot_monthly : s.monthly_rate;
            const bState = (!overQuota && refMonthly) ? getCardBudgetState(refMonthly, count) : null;
            const isOverBudget = bState && bState.level === "danger";
            btn.className = "sku-card" + (currentMode === "other" && sizeHiddenEl.value === s.name ? " is-selected" : "") + (overQuota ? " is-unavailable" : "") + (isOverBudget ? " is-over-budget" : "");
            btn.dataset.sku = s.name;
            btn.dataset.arch = s.arch;
            btn.dataset.mode = "other";
            if (!refMonthly && !s.spot_monthly) btn.dataset.unpriced = "1";
            const sTag = seriesLabels[s.series] || ((s.series || "其他") + " 系");
            const sym = cSym();
            const badgeHtml = isOverBudget && refMonthly
                ? '<span class="badge text-bg-danger"><i class="bi bi-exclamation-octagon-fill me-1"></i>' + (refMonthly <= bState.rem ? ('含IP ' + sym + bState.monthlyTotal.toFixed(2)) : (sym + refMonthly.toFixed(2))) + '/月 · 超余额</span>'
                : (otherSpot && s.spot_monthly
                    ? '<span class="badge text-bg-primary">Spot ' + sym + s.spot_monthly.toFixed(2) + '/月</span>'
                    : s.monthly_rate
                    ? '<span class="badge text-bg-light border text-dark">按需 ' + sym + s.monthly_rate.toFixed(2) + '/月</span>'
                    : (s.spot_monthly ? '<span class="badge text-bg-primary">Spot ' + sym + s.spot_monthly.toFixed(2) + '/月</span>' : '<span class="badge text-bg-secondary">暂无区域报价</span>'));
            const subLine = overQuota
                ? ('<span class="text-danger fw-semibold">' + count + ' 台需 ' + need + ' 核，超出剩余配额（' + cap + ' 核）</span>')
                : (isOverBudget
                    ? ('<span class="text-danger fw-semibold">含IP月耗 ' + sym + bState.monthlyTotal.toFixed(2) + ' 已超剩余 ' + sym + bState.rem.toFixed(2) + '（约 ' + bState.daysLeft + ' 天耗尽）</span>')
                    : (s.spot_monthly
                        ? ('Spot 参考 ' + sym + s.spot_monthly.toFixed(2) + '/月')
                        : (s.monthly_rate ? (sym + s.hourly_rate.toFixed(4) + '/h') : '微软未公布该区零售价')));
            btn.innerHTML =
                '<div class="d-flex justify-content-between align-items-center gap-1">' +
                '<strong class="small">' + (isOverBudget ? '<i class="bi bi-exclamation-circle-fill text-danger me-1"></i>' : '') + s.name.replace("Standard_", "") + '</strong>' +
                badgeHtml +
                '</div>' +
                '<div class="small text-body-secondary mt-1">' + s.vcpus + 'C ' + s.memory_gb + 'G · ' + s.arch + ' · ' + sTag + '</div>' +
                '<div class="small text-muted mt-1">' + subLine + '</div>';
            otherCardsEl.appendChild(btn);
        });
        bindCardClicks();
    }

    function syncAllowedPills() {
        document.querySelectorAll(".allowed-loc-pill").forEach(function (pill) {
            const active = pill.dataset.location === locEl.value;
            pill.classList.toggle("btn-primary", active);
            pill.classList.toggle("btn-outline-secondary", !active);
        });
        document.querySelectorAll("#scan-matrix-wrap tr[data-loc]").forEach(function (tr) {
            tr.classList.toggle("is-active-loc", tr.dataset.loc === locEl.value);
        });
    }

    let regionVersion = 0;
    const scannedRegions = new Set();
    const presets = document.getElementById("preset-list");
    const presetStatus = document.getElementById("preset-status");
    const storageKey = "az100.vm." + form.elements.expected_subscription.value;
    const msg = (zh, en) => document.documentElement.lang === "en" ? en : zh;
    let saved = [], applying = null;
    try {
        const parsed = JSON.parse(localStorage.getItem(storageKey));
        if (Array.isArray(parsed)) saved = parsed.filter(p => p && typeof p.name === "string").slice(0, 20);
    } catch {}
    function listPresets() {
        if (!saved.length) {
            presets.replaceChildren(new Option(msg("暂无已保存模板", "No saved presets yet"), ""));
            presets.disabled = true;
        } else {
            presets.replaceChildren(...saved.map((p, i) => new Option(p.name + " · " + p.location, i)));
            presets.disabled = false;
        }
        const applyBtn = document.getElementById("preset-apply");
        const removeBtn = document.getElementById("preset-remove");
        applyBtn.disabled = !saved.length;
        removeBtn.disabled = !saved.length;
        applyBtn.classList.toggle("btn-primary", saved.length > 0);
        applyBtn.classList.toggle("btn-outline-secondary", !saved.length);
    }
    function storePresets() {
        listPresets();
        try {
            localStorage.setItem(storageKey, JSON.stringify(saved));
            presetStatus.textContent = msg("已更新本机模板。", "Local presets updated.");
        } catch { presetStatus.textContent = msg("浏览器无法保存设置。", "Browser storage unavailable."); }
    }
    listPresets();
    document.getElementById("preset-save").onclick = () => {
        if (checkedRegion !== locEl.value || !sizeHiddenEl.value || saved.length >= 20) {
            presetStatus.textContent = msg("请先选好机型，最多保存 20 份模板。","Choose a size first. Limit 20 presets.");
            return;
        }
        const name = prompt(msg("模板名称", "Preset name"))?.trim().slice(0,40);
        if (!name) return;
        saved.unshift({name, location:locEl.value, sku:sizeHiddenEl.value, mode:currentMode, os:osEl.value,
            disk:diskEl.value, type:diskTypeEl.value, ipv4:ipEl.checked, ipv6:ipv6El.checked});
        storePresets();
    };
    document.getElementById("preset-remove").onclick = () => { saved.splice(presets.selectedIndex, 1); storePresets(); };
    document.getElementById("preset-apply").onclick = () => {
        const p = saved[presets.selectedIndex];
        if (!p || ![...locEl.options].some(o => o.value === p.location && !o.disabled)) {
            presetStatus.textContent = msg("模板区域不可用。", "Region unavailable.");
            return;
        }
        locEl.value = p.location;
        runRegionCheck(false);
        applying = p;
        presetStatus.textContent = msg("正在核对区域快照，如无快照请同步后重新应用。","Checking cache. If empty, sync and apply again.");
    };
    let regionTimer;
    function runRegionCheck(forceRefresh) {
        applying = null;
        checkedRegion = "";
        lastCuratedSkus = [];
        cachedSpotList = [];
        cachedOtherList = [];
        regionCoresRemaining = null;
        for (const el of [freeCardsEl, spotCardsEl, otherCardsEl, otherSizeEl, quotasEl]) {
            if (el) el.replaceChildren();
        }
        clearQuote();
        clearTimeout(regionTimer);
        ++regionVersion;
        clearTimeout(timer);
        ++quoteVersion;
        activeQuote = null;
        field("total").textContent = "—";
        previewEl.textContent = "等待区域预检…";
        form.querySelector('button[type="submit"]').disabled = true;
        syncAllowedPills();
        statusEl.textContent = "正在准备检测可用机型与配额…";
        regionTimer = setTimeout(() => readRegion(forceRefresh), 250);
    }
    function setSyncBtnBusy(btn, busy) {
        if (window.AzureSyncProgress) window.AzureSyncProgress.setBusy(btn, busy);
        else if (btn) btn.disabled = Boolean(busy);
    }

    function createSyncProgress(container, stages, estMs) {
        if (window.AzureSyncProgress) return window.AzureSyncProgress.start(container, stages, estMs);
        return { finish: () => {}, fail: () => {} };
    }

    const regionProgressEl = document.getElementById("region-check-progress");

    async function readRegion(forceRefresh) {
        const version = ++regionVersion;
        syncAllowedPills();
        statusEl.textContent = forceRefresh ? "正在同步本区机型与报价…" : "正在读取本区快照…";
        setSyncBtnBusy(checkBtn, true);
        const regionProg = forceRefresh ? createSyncProgress(regionProgressEl, [
            { at: 0, text: "连接 Azure 查询 " + locEl.value + " 核数配额…" },
            { at: 28, text: "扫描本区可开机型清单与区域限制…" },
            { at: 62, text: "同步 Retail 按需与 Spot 实时报价…" },
            { at: 84, text: "核算学生 750h 免费池与余额预算…" }
        ], 11000) : null;
        try {
            const url = new URL(form.dataset.regionCheckUrl, window.location.origin);
            url.searchParams.set("location", locEl.value);
            url.searchParams.set(forceRefresh ? "refresh" : "cached", "1");
            if (!forceRefresh && scannedRegions.has(locEl.value)) url.searchParams.set("fill_prices", "1");
            const res = await fetch(url.toString(), { headers: { "Accept": "application/json", "X-Expected-Subscription": form.elements.expected_subscription.value } });
            const data = await readPanelJson(res);
            if (version !== regionVersion) return;
            if (!res.ok) throw new Error(data.error || "查询失败");

            if (data.cached === false) {
                statusEl.textContent = "本区暂无有效快照，请点击上方「同步本区机型与报价」读取机型、配额与价格。";
                quotasEl.replaceChildren();
                if (regionProgressEl) regionProgressEl.classList.add("d-none");
                return;
            }
            checkedRegion = locEl.value;
            quotasEl.replaceChildren();
            if (data.currency || (data.budget && data.budget.currency)) {
                setActiveCurrency(data.currency || data.budget.currency);
            }
            if (data.budget) {
                regionBudget = data.budget;
                renderExistingVmsPanel(regionBudget);
            }
            const qSummary = data.quota_summary;
            regionCoresRemaining = (qSummary && qSummary.has_cores_quota) ? Number(qSummary.cores_remaining) : null;
            if (regionCoresRemaining === null) {
                const cObj = (data.quotas || []).find(q => String(q.name || "").toLowerCase() === "cores");
                if (cObj) regionCoresRemaining = Number(cObj.remaining);
            }
            skuMetaByName = {};
            [...(data.skus || []), ...(data.spot_bargains || []), ...(data.other_skus || [])].forEach(item => {
                if (item && item.name) {
                    skuMetaByName[item.name] = { vcpus: Number(item.vcpus || 0), family_remaining: item.family_remaining };
                }
            });
            if (qSummary && Array.isArray(qSummary.badges)) {
                const toneMap = {
                    primary: "text-bg-primary",
                    ok: "text-bg-success",
                    warn: "text-bg-warning text-dark",
                    danger: "text-bg-danger",
                    neutral: "text-bg-light border text-dark"
                };
                qSummary.badges.forEach(function (item) {
                    const badge = document.createElement("span");
                    badge.className = "badge " + (toneMap[item.tone] || "text-bg-light border text-dark");
                    badge.textContent = item.text;
                    quotasEl.appendChild(badge);
                });
                if (qSummary.headline) {
                    const note = document.createElement("div");
                    note.className = "small text-body-secondary w-100 mt-1";
                    note.textContent = qSummary.headline;
                    quotasEl.appendChild(note);
                }
            } else {
                const cores = (data.quotas || []).find(q => String(q.name || "").toLowerCase() === "cores");
                if (cores) {
                    const badge = document.createElement("span");
                    badge.className = "badge " + (cores.remaining > 0 ? "text-bg-success" : "text-bg-danger");
                    badge.textContent = "本区核数余量：剩 " + cores.remaining + "/" + cores.limit + " 核";
                    quotasEl.appendChild(badge);
                }
            }

            lastCuratedSkus = data.skus || [];
            renderFreeCards(lastCuratedSkus);

            cachedSpotList = data.spot_bargains || [];
            renderSpotCards();

            const availCurated = (data.skus || []).filter(s => s.available);
            const allOtherAvail = data.other_skus || [];
            cachedOtherList = allOtherAvail;
            renderOtherCards();

            otherSizeEl.replaceChildren();
            if (availCurated.length || allOtherAvail.length) {
                if (availCurated.length) {
                    const freeGrp = document.createElement("optgroup");
                    freeGrp.label = "学生候选机型";
                    availCurated.forEach(s => {
                        const opt = document.createElement("option");
                        opt.value = s.name;
                        opt.dataset.arch = s.arch;
                        opt.textContent = s.label || s.name;
                        freeGrp.appendChild(opt);
                    });
                    otherSizeEl.appendChild(freeGrp);
                }
                if (allOtherAvail.length) {
                    const otherGrp = document.createElement("optgroup");
                    otherGrp.label = "当前区域全系列可用机型（按需 / Spot）";
                    allOtherAvail.forEach(function (s) {
                        const opt = document.createElement("option");
                        opt.value = s.name;
                        opt.dataset.arch = s.arch;
                        const parts = [];
                        if (s.monthly_rate) parts.push("按需 " + cSym() + s.monthly_rate.toFixed(2) + "/月");
                        if (s.spot_monthly) parts.push("Spot " + cSym() + s.spot_monthly.toFixed(2) + "/月");
                        const priceNote = parts.length ? parts.join(" · ") : "可开";
                        opt.textContent = s.name.replace("Standard_", "") + " (" + s.vcpus + "C " + s.memory_gb + "G · " + s.arch + " · " + priceNote + ")";
                        otherGrp.appendChild(opt);
                    });
                    otherSizeEl.appendChild(otherGrp);
                }
            } else {
                const emptyOpt = document.createElement("option");
                emptyOpt.value = "";
                emptyOpt.textContent = "该区域无可用配额或全部机型受限";
                otherSizeEl.appendChild(emptyOpt);
            }

            bindCardClicks();
            if (currentMode === "free") {
                const currentCard = freeCardsEl.querySelector('.sku-card.is-selected:not(.is-unavailable)');
                const currentRem = currentCard ? Number(currentCard.dataset.remHours || 750) : 0;
                const fullPoolCard = Array.from(freeCardsEl.querySelectorAll('.sku-card:not(.is-unavailable)'))
                    .find(c => Number(c.dataset.remHours || 750) >= 730 * Number(countEl.value || 1));
                const selectedCard = (currentCard && (userPickedSku || currentRem >= 730 * Number(countEl.value || 1)) ? currentCard : null)
                    || fullPoolCard
                    || currentCard
                    || freeCardsEl.querySelector('.sku-card:not(.is-unavailable)')
                    || freeCardsEl.querySelector('.sku-card');
                selectSkuCard(selectedCard, { auto: true });
            } else if (currentMode === "spot") {
                const selectedCard = spotCardsEl.querySelector('.sku-card.is-selected')
                    || spotCardsEl.querySelector('.sku-card');
                if (selectedCard) {
                    selectSkuCard(selectedCard, { auto: true });
                } else {
                    sizeHiddenEl.value = "";
                }
            } else if (currentMode === "other") {
                const selectedCard = otherCardsEl.querySelector('.sku-card.is-selected')
                    || otherCardsEl.querySelector('.sku-card:not([data-unpriced="1"]):not(.is-unavailable)')
                    || otherCardsEl.querySelector('.sku-card:not(.is-unavailable)')
                    || otherCardsEl.querySelector('.sku-card');
                if (selectedCard) {
                    selectSkuCard(selectedCard, { auto: true });
                } else {
                    sizeHiddenEl.value = otherSizeEl.value || "";
                }
            }
            if (applying && applying.location === locEl.value) {
                const p = applying;
                applying = null;
                const card = [...form.querySelectorAll(".sku-card")].find(c => c.dataset.sku === p.sku &&
                    c.dataset.mode === p.mode && !c.disabled && !c.classList.contains("is-unavailable") && c.dataset.unpriced !== "1");
                if (!card) {
                    clearQuote();
                    sizeHiddenEl.value = "";
                    form.querySelector('button[type="submit"]').disabled = true;
                    statusEl.textContent = presetStatus.textContent = msg("模板机型不可用，请手动选择。","Preset size unavailable. Select a size.");
                    return;
                }
                setActiveMode(p.mode);
                selectSkuCard(card);
                for (const [el, val] of [[osEl,p.os],[diskTypeEl,p.type],[diskEl,p.disk]]) {
                    if ([...el.options].some(o=>o.value === val && !o.disabled)) el.value = val;
                    el.dispatchEvent(new Event("change", {bubbles:true}));
                }
                ipEl.checked = p.ipv4 === true;
                ipv6El.checked = ipEl.checked && p.ipv6 === true;
                ipEl.dispatchEvent(new Event("change", {bubbles:true}));
                presetStatus.textContent = msg("请复核系统、磁盘、网络和报价后提交。","Review the OS, disk, network and cost before submitting.");
                updatePreview();
            }
            const hasAvailInRegion = availCurated.length > 0 || cachedSpotList.length > 0 || allOtherAvail.length > 0;
            statusEl.textContent = hasAvailInRegion
                ? ((forceRefresh ? "已同步 " : "本地快照 · ") + locEl.value + " 可用机型与配额")
                : (locEl.value + " 无任何可用机型/配额，请切换上方其他区域");
            if (data.prices_missing) statusEl.textContent += " · 暂无本区实时报价，所示价格仅供参考";
            if (regionProg) {
                regionProg.finish("已完成 " + locEl.value + " 配额与报价同步", 1400);
            }
        } catch (err) {
            if (version !== regionVersion) return;
            checkedRegion = "";
            statusEl.textContent = "预检失败：" + (err.message || "请确认订阅权限或稍后重试");
            if (regionProg) regionProg.fail(err.message || "同步失败");
        } finally {
            if (version !== regionVersion) return;
            setSyncBtnBusy(checkBtn, false);
            updatePreview();
        }
    }

    let quoteVersion = 0;
    let activeQuote = null;
    let submitting = false;
    const quoteKey = () => JSON.stringify([locEl.value, sizeHiddenEl.value, countEl.value,
        diskEl.value, diskTypeEl.value, ipEl.checked, spotEl.checked]);
    function acceptQuote(key, total, balance, incomplete) {
        if (key !== quoteKey() || checkedRegion !== locEl.value || !sizeHiddenEl.value) return;
        activeQuote = {key, total, balance, incomplete};
        form.querySelector('button[type="submit"]').disabled = submitting || updateCoreQuotaGuard();
    }
    function offerRetry(label, retry) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "btn btn-outline-primary btn-sm ms-2";
        button.textContent = label;
        button.addEventListener("click", retry, {once: true});
        previewEl.append(button);
    }
    let timer;
    let exemptCheckTimer = null;
    const animState = {};
    const field = key => document.getElementById("quote-" + key);

    function resetExemptChecks() {
        clearTimeout(exemptCheckTimer);
        for (const id of ["check-total", "check-compute", "check-disk", "check-ip"]) {
            const el = document.getElementById(id);
            if (el) el.classList.remove("is-drawn");
        }
    }

    function animateAmount(key, targetVal, opts) {
        const el = field(key);
        if (!el) return;
        const prefix = (opts && opts.prefix) || "";
        const plusPositive = Boolean(opts && opts.plusPositive);
        const startVal = typeof animState[key] === "number" ? animState[key] : targetVal;
        if (animState[key + "_raf"]) cancelAnimationFrame(animState[key + "_raf"]);
        const fmt = v => (plusPositive && v > 0.004 ? "+" : "") + prefix + cSym() + Math.max(0, v).toFixed(2);
        if (reducedMotion.matches || Math.abs(startVal - targetVal) < 0.005) {
            animState[key] = targetVal;
            el.textContent = fmt(targetVal);
            return;
        }
        const startTime = performance.now();
        const duration = 420;
        const step = now => {
            const t = Math.min(1, (now - startTime) / duration);
            const eased = 1 - Math.pow(1 - t, 3);
            const cur = startVal + (targetVal - startVal) * eased;
            animState[key] = cur;
            el.textContent = fmt(cur);
            if (t < 1) {
                animState[key + "_raf"] = requestAnimationFrame(step);
            } else {
                animState[key] = targetVal;
                el.textContent = fmt(targetVal);
            }
        };
        animState[key + "_raf"] = requestAnimationFrame(step);
    }

    // D&D ground treasure mound using sculpted bullion SVG symbols & multi-layered landing sparkle
    function renderCoinStacks(amount) {
        if (!coinLayers) return;
        const fragment = document.createDocumentFragment();
        const svgNS = "http://www.w3.org/2000/svg";
        const auraEl = document.getElementById("coin-aura");
        if (auraEl) {
            auraEl.style.opacity = amount && amount > 0 ? "0.75" : "0.18";
            auraEl.classList.remove("coin-aura");
            void auraEl.getBoundingClientRect();
            auraEl.classList.add("coin-aura");
        }
        function add(symbol, x, y, delay, rot, scale) {
            const g = document.createElementNS(svgNS, "g");
            const tf = ["translate(" + x + "," + y + ")"];
            if (rot) tf.push("rotate(" + rot + ")");
            if (scale && scale !== 1) tf.push("scale(" + scale + ")");
            g.setAttribute("transform", tf.join(" "));
            const part = document.createElementNS(svgNS, "use");
            part.setAttribute("href", "#" + symbol);
            part.setAttribute("class", symbol);
            part.style.animationDelay = delay + "ms";
            g.append(part);
            fragment.append(g);
        }
        // Sculpted treasure hoard coordinates ordered back-to-front so mound rises organically
        const HOARD_SLOTS = [
            // Back & ground base contour
            [56, 81, -4, 0.94], [103, 81, 5, 0.94], [79, 82, 0, 0.96],
            [36, 83, -11, 0.92], [124, 83, 12, 0.92],
            [68, 76, 3, 0.95], [91, 76, -4, 0.95], [47, 78, -8, 0.94],
            [113, 78, 7, 0.93], [22, 85, -18, 0.86], [137, 85, 16, 0.86],
            // Second mound layer + short natural mini-piles
            [79, 71, -2, 0.96], [60, 72, 6, 0.95], [99, 72, -6, 0.95],
            [42, 74, 14, 0.91], [118, 74, -13, 0.91],
            [70, 66, -3, 0.96], [89, 67, 4, 0.96], [53, 68, -7, 0.93],
            // Upper crown & leaning treasure pieces
            [79, 61, 2, 0.97], [65, 61, -9, 0.94], [94, 62, 8, 0.94],
            [108, 69, -4, 0.93], [46, 84, 3, 0.96], [104, 84, -3, 0.96],
            [75, 56, -4, 0.97], [86, 56, 5, 0.96], [60, 57, 11, 0.92],
            // Peak overflow & foreground spilled coins
            [79, 51, 0, 0.98], [70, 51, -6, 0.95], [90, 52, 7, 0.94],
            [67, 85, -2, 0.98], [91, 85, 2, 0.98], [79, 46, 3, 0.98]
        ];
        if (amount !== null) {
            if (amount > 0) {
                const count = Math.min(HOARD_SLOTS.length, Math.max(5, Math.round(Math.log1p(amount) * 5.8)));
                for (let i = 0; i < count; i++) {
                    const [x, y, rot, sc] = HOARD_SLOTS[i];
                    add("gold-piece", x, y, i * 24, rot, sc);
                }
                const topIdx = Math.max(0, count - 1);
                const topY = HOARD_SLOTS[topIdx][1];
                add("coin-star", 79, topY - 12, 180 + count * 18, 0, 1.05);
                add("coin-star", 48, 68, 280 + count * 16, 15, 0.85);
                add("coin-star", 112, 70, 350 + count * 16, -15, 0.85);
                add("coin-mote", 62, topY - 4, 210 + count * 15, 0, 1);
                add("coin-mote", 96, topY, 260 + count * 15, 0, 0.9);
                add("coin-mote", 82, topY - 10, 330 + count * 15, 0, 1.1);
            } else {
                add("coin-mint-zero", 86, 72, 0, 0, 1.05);
                add("coin-star", 107, 56, 190, 0, 0.9);
                add("coin-mote", 72, 58, 240, 0, 0.9);
            }
        }
        coinLayers.replaceChildren(fragment);
    }

    function clearQuote() {
        for (const key of ["total", "compute", "disk", "ip", "existing", "after"]) {
            cancelAnimationFrame(animState[key + "_raf"]);
            delete animState[key];
            field(key).textContent = "—";
        }
        cancelAnimationFrame(animState.vaultRaf);
        delete animState.vaultAfter;
        resetExemptChecks();
        if (bankDeductEl) bankDeductEl.classList.remove("is-cut", "is-free", "is-over");
        if (bankBalAfterEl) bankBalAfterEl.classList.remove("is-over");
        for (const el of [bankBalAfterEl, bankBalBeforeEl, bankDeductEl]) if (el) el.textContent = "—";
        if (cardValidThruEl) cardValidThruEl.textContent = "—";
        for (const bar of [vaultMeterRemainEl, vaultMeterDeductEl]) if (bar) bar.style.width = "0%";
        document.querySelectorAll(".ledger-bar-fill").forEach(el => el.style.width = "0%");
        document.querySelectorAll(".ledger-sub").forEach(el => el.textContent = "—");
        if (auditListEl) auditListEl.replaceChildren();
        previewEl.classList.remove("quote-danger");
        if (diskWarnEl) diskWarnEl.classList.add("d-none");
        renderCoinStacks(null);
    }

    function updatePreview() {
        const version = ++quoteVersion;
        activeQuote = null;
        form.querySelector('button[type="submit"]').disabled = true;
        clearTimeout(timer);
        resetExemptChecks();
        updateWarningsAndBadges();
        if (checkedRegion !== locEl.value) {
            form.querySelector('button[type="submit"]').disabled = true;
            clearQuote();
            previewEl.textContent = "请先完成当前区域预检。";
            offerRetry("同步本区机型与报价", () => checkBtn.click());
            return;
        }
        field("summary").textContent = [locEl.value, sizeHiddenEl.value.replace("Standard_", ""), countEl.value + " 台"].join(" · ");
        updateCoreQuotaGuard();
        if (!sizeHiddenEl.value) {
            clearQuote();
            previewEl.textContent = "请选择可用机型。";
            return;
        }
        previewEl.textContent = "正在按已缓存单价试算…";
        document.getElementById("sku-allowance").textContent = "";
        timer = setTimeout(() => fetchQuote(version), 210);
    }

    async function fetchQuote(version) {
        const key = quoteKey();

        try {
            const res = await fetch(form.dataset.simulateUrl, {
                method: "POST",
                headers: { "Content-Type": "application/json", "X-CSRFToken": csrfHeader },
                body: JSON.stringify({
                    credential_id: Number(form.dataset.credentialId),
                    location: locEl.value,
                    fetch_live_prices: false,
                    load_inventory: false,
                    simulated_items: [{
                        sku: sizeHiddenEl.value,
                        location: locEl.value,
                        count: Number(countEl.value || 1),
                        disk_gb: Number(diskEl.value || 64),
                        disk_type: diskTypeEl.value,
                        with_public_ip: ipEl.checked,
                        use_spot: spotEl.checked,
                        hours_per_day: 24
                    }]
                })
            });
            const data = await readPanelJson(res);
            if (version !== quoteVersion) return;
            if (!res.ok) throw new Error(data.error || "费用暂不可用");
            didInitialInventorySync = Boolean(data.inventory_complete);
            const b = data.baseline;
            const p = data.projected;
            if (b && b.currency) setActiveCurrency(b.currency);
            if (b && typeof b.estimated_remaining === "number") {
                const prevRem = regionBudget ? regionBudget.estimated_remaining : null;
                const prevHoursJson = regionBudget ? JSON.stringify(regionBudget.hours_by_sku || {}) : "";
                const nextHoursJson = JSON.stringify(b.hours_by_sku || {});
                const liveVms = (b.vm_breakdown || []).filter(v => !v.simulated).map(v => ({
                    name: v.name,
                    location: v.location,
                    sku: v.sku,
                    power_state: v.power_state,
                    ip_count: v.ip_count || 0,
                    ip_monthly_cost: v.ip_monthly_cost || 0,
                    monthly_compute_cost: v.monthly_compute_cost || 0,
                    free_hours_covered: v.free_hours_covered || 0,
                    rate_source: v.rate_source || ""
                }));
                regionBudget = {
                    ...(regionBudget || {}),
                    estimated_remaining: b.estimated_remaining,
                    spendable_after_reserve: b.spendable_after_reserve,
                    baseline_monthly: b.monthly_burn,
                    days_until_reset: b.days_until_reset,
                    balance_confirmed: b.balance_confirmed,
                    days_elapsed_since_calibration: b.days_elapsed_since_calibration,
                    hours_by_sku: b.hours_by_sku || {},
                    hours_per_sku: b.hours_per_sku ?? 750,
                    free_disks_used: b.free_disks_used ?? 0,
                    free_disks_limit: b.free_disks_limit ?? 2,
                    free_disks_left: Math.max(0, Number(b.free_disks_limit || 0) - Number(b.free_disks_used || 0)),
                    total_ip_count: b.total_ip_count ?? 0,
                    inventory_complete: Boolean(data.inventory_complete),
                    existing_vms: liveVms
                };
                renderExistingVmsPanel(regionBudget);
                if (prevHoursJson !== nextHoursJson && lastCuratedSkus.length) {
                    renderFreeCards(lastCuratedSkus);
                    if (currentMode === "free" && !userPickedSku) {
                        const needH = 730 * Number(countEl.value || 1);
                        const curCard = freeCardsEl.querySelector('.sku-card[data-sku="' + sizeHiddenEl.value + '"]:not(.is-unavailable)');
                        const curRem = curCard ? Number(curCard.dataset.remHours || 0) : 0;
                        const betterCard = Array.from(freeCardsEl.querySelectorAll('.sku-card:not(.is-unavailable)'))
                            .find(c => Number(c.dataset.remHours || 0) >= needH);
                        if (betterCard && curRem < needH && betterCard.dataset.sku !== sizeHiddenEl.value) {
                            selectSkuCard(betterCard, { auto: true });
                            return;
                        }
                    }
                }
                if (prevRem === null || Math.abs(prevRem - b.estimated_remaining) > 0.01) {
                    renderSpotCards();
                    renderOtherCards();
                }
            }
            if (quoteHeadEl) {
                quoteHeadEl.classList.remove("is-danger", "is-tight");
            }
            if (p.unpriced_skus?.includes(sizeHiddenEl.value)) {
                field("total").textContent = "待报价";
                field("compute").textContent = "待报价";
                const subCompEl = document.getElementById("ledger-sub-compute");
                if (subCompEl) subCompEl.textContent = "微软未公布该机型该区零售价";
                const balCur = Number(b.estimated_remaining);
                if (Number.isFinite(balCur)) {
                    if (bankBalBeforeEl) bankBalBeforeEl.textContent = cSym() + balCur.toFixed(2);
                    if (bankDeductEl) bankDeductEl.textContent = "缺计算报价";
                    if (bankBalAfterEl) bankBalAfterEl.textContent = "余额 " + cSym() + balCur.toFixed(2);
                }
                if (cardValidThruEl) cardValidThruEl.textContent = (b.reset_date ? b.reset_date.slice(5, 7) + "/" + b.reset_date.slice(8, 10) : "—") + (b.days_until_reset != null ? " · 余" + b.days_until_reset + "天" : "");
                field("disk").textContent = cSym() + Math.max(0, p.disk_monthly - b.disk_monthly).toFixed(2);
                field("ip").textContent = cSym() + Math.max(0, p.ip_monthly - b.ip_monthly).toFixed(2);
                field("existing").textContent = cSym() + b.monthly_burn.toFixed(2);
                field("after").textContent = "待补算力单价";
                previewEl.textContent = "未取得此机型的该区零售单价，建议改选带有具体月费的机型（如 B2ts_v2 / B2ats_v2）。";
                renderCoinStacks(0);
                acceptQuote(key, "待报价", "待核对", true);
                return;
            }
            const remaining = Object.entries(b.hours_by_sku).map(([name, used]) => {
                const remH = Math.max(0, Math.floor(b.hours_per_sku - used));
                const shortName = name.replace("Standard_", "");
                return shortName + " 预计余 " + remH + "h";
            });
            document.getElementById("sku-allowance").textContent = remaining.length
                ? "按方案估算的免费计算时长：" + remaining.join(" / ")
                : "本订阅当前未计入免费计算时长。";
            const money = value => cSym() + value.toFixed(2);
            const deltaDisk = Math.max(0, p.disk_monthly - b.disk_monthly);
            if (diskWarnEl && diskAlertEl) {
                const slotsLeft = Math.max(0, Number(b.free_disks_limit || 0) - Number(b.free_disks_used || 0));
                if (deltaDisk === 0 && diskTypeEl.value === "Premium_LRS" && Number(diskEl.value) === 64) {
                    diskAlertEl.className = "alert alert-success small py-2 mb-0";
                    diskAlertEl.textContent = "系统盘享 " + cSym() + "0/月 豁免（还剩 " + slotsLeft + "/" + b.free_disks_limit + " 个 64G P6 免费盘名额" + (spotEl.checked ? " · 开 Spot 抢占式同样免系统盘费用" : "") + "）。";
                    diskWarnEl.classList.remove("d-none");
                } else if (deltaDisk > 0) {
                    diskAlertEl.className = "alert alert-warning small py-2 mb-0";
                    diskAlertEl.textContent = "本次系统盘预计新增 " + money(deltaDisk) + "/月" + (slotsLeft === 0 ? "（2 个免费 64G P6 名额已占满；第 3 台或 Spot 机改选 32G / Standard HDD 更省钱）。" : "（所选容量或类型未按 P6 64G 免费抵扣）。");
                    diskWarnEl.classList.remove("d-none");
                }
            }
            const deltaTotal = Math.max(0, p.monthly_burn - b.monthly_burn);
            const deltaCompute = Math.max(0, p.compute_monthly - b.compute_monthly);
            const deltaIp = Math.max(0, p.ip_monthly - b.ip_monthly);

            resetExemptChecks();
            field("total").classList.toggle("long-price", deltaTotal >= 1000);
            animateAmount("total", deltaTotal, { plusPositive: true });
            animateAmount("compute", deltaCompute);
            animateAmount("disk", deltaDisk);
            animateAmount("ip", deltaIp);
            animateAmount("existing", b.monthly_burn);
            animateAmount("after", p.monthly_burn);
            renderCoinStacks(deltaTotal);

            const availBal = Number((b && typeof b.estimated_remaining === "number") ? b.estimated_remaining : (p.estimated_remaining || 0));
            const balAfterOneMonth = availBal - p.monthly_burn;
            const balFresh = Boolean(b.balance_confirmed) && Number(b.days_elapsed_since_calibration || 0) < 1;
            if (bankBalBeforeEl) bankBalBeforeEl.textContent = (balFresh ? "" : "估 ") + money(availBal);
            if (bankDeductEl) {
                bankDeductEl.classList.remove("is-cut", "is-free", "is-over");
                if (p.monthly_burn <= 0.004) {
                    bankDeductEl.textContent = cSym() + "0.00 免扣";
                    bankDeductEl.classList.add("is-free");
                } else {
                    bankDeductEl.textContent = "-" + money(p.monthly_burn) + "/月";
                    if (balAfterOneMonth < 0) bankDeductEl.classList.add("is-over");
                    void bankDeductEl.offsetWidth;
                    bankDeductEl.classList.add("is-cut");
                }
            }
            if (bankBalAfterEl) {
                bankBalAfterEl.classList.toggle("is-over", balAfterOneMonth < 0);
                const startRem = typeof animState.vaultAfter === "number" ? animState.vaultAfter : availBal;
                if (animState.vaultRaf) cancelAnimationFrame(animState.vaultRaf);
                const fmtRem = v => (v >= 0 ? ("月后余 " + money(v)) : ("不足 " + money(Math.abs(v))));
                if (reducedMotion.matches || Math.abs(startRem - balAfterOneMonth) < 0.005) {
                    animState.vaultAfter = balAfterOneMonth;
                    bankBalAfterEl.textContent = fmtRem(balAfterOneMonth);
                } else {
                    const t0 = performance.now();
                    const dur = 520;
                    const tickVault = now => {
                        const t = Math.min(1, (now - t0) / dur);
                        const eased = 1 - Math.pow(1 - t, 3);
                        const cur = startRem + (balAfterOneMonth - startRem) * eased;
                        animState.vaultAfter = cur;
                        bankBalAfterEl.textContent = fmtRem(cur);
                        if (t < 1) {
                            animState.vaultRaf = requestAnimationFrame(tickVault);
                        } else {
                            animState.vaultAfter = balAfterOneMonth;
                            bankBalAfterEl.textContent = fmtRem(balAfterOneMonth);
                        }
                    };
                    animState.vaultRaf = requestAnimationFrame(tickVault);
                }
            }
            if (vaultMeterRemainEl && vaultMeterDeductEl) {
                const denom = Math.max(0.01, availBal);
                const remPct = Math.max(0, Math.min(100, (Math.max(0, balAfterOneMonth) / denom) * 100));
                const cutPct = Math.max(0, Math.min(100 - remPct, (p.monthly_burn / denom) * 100));
                vaultMeterRemainEl.classList.toggle("is-full", cutPct < 0.5);
                vaultMeterRemainEl.style.width = remPct.toFixed(1) + "%";
                vaultMeterDeductEl.classList.toggle("is-over", balAfterOneMonth < 0);
                vaultMeterDeductEl.style.width = (balAfterOneMonth < 0 ? Math.max(cutPct, 100 - remPct) : cutPct).toFixed(1) + "%";
            }
            if (cardValidThruEl) {
                const rawReset = String((b && b.reset_date) || (p && p.reset_date) || "").trim();
                const remDays = (b && b.days_until_reset != null) ? b.days_until_reset : (p ? p.days_until_reset : null);
                const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(rawReset);
                if (m) {
                    const mmYy = m[2] + "/" + m[1].slice(2);
                    cardValidThruEl.textContent = remDays != null ? (mmYy + " · 余" + remDays + "天") : mmYy;
                    if (cardValidThruBoxEl) cardValidThruBoxEl.title = "额度有效期 / 重置日：" + rawReset;
                } else {
                    cardValidThruEl.textContent = remDays != null ? ("余 " + remDays + " 天") : "未设重置日";
                    if (cardValidThruBoxEl) cardValidThruBoxEl.title = "可在成本规划页同步或设置订阅重置日";
                }
            }

            exemptCheckTimer = setTimeout(() => {
                if (version !== quoteVersion) return;
                const toggleDraw = (id, zero) => {
                    const el = document.getElementById(id);
                    if (el) el.classList.toggle("is-drawn", zero);
                };
                toggleDraw("check-total", deltaTotal <= 0.004);
                toggleDraw("check-compute", deltaCompute <= 0.004);
                toggleDraw("check-disk", deltaDisk <= 0.004);
                toggleDraw("check-ip", deltaIp <= 0.004);
            }, 460);

            // Bank-grade per-row progress bars & micro-labels
            const simulated = p.vm_breakdown.filter(item => item.simulated);
            const vm = simulated[0];
            const billedHours = simulated.reduce((hours, item) => hours + item.billed_hours, 0);
            const afterSafe = Math.max(0.01, p.monthly_burn);
            const setBar = (id, pct, cls) => {
                const el = document.getElementById(id);
                if (!el) return;
                el.style.width = Math.min(100, Math.max(0, pct)).toFixed(1) + "%";
                if (cls) el.className = "ledger-bar-fill " + cls;
            };
            const setSub = (id, text) => {
                const el = document.getElementById(id);
                if (el) el.textContent = text;
            };

            if (vm.is_free_sku && deltaCompute === 0) {
                setSub("ledger-sub-compute", "免算力池抵扣 " + Math.round(p.free_hours_used - b.free_hours_used) + "h · " + money(0));
                setBar("ledger-bar-compute", 100, "bar-emerald");
            } else {
                setSub("ledger-sub-compute", vm.rate_source + " " + cSym() + vm.hourly_rate + "/h" + (billedHours > 0 ? (" · 计费 " + Math.round(billedHours) + "h") : ""));
                setBar("ledger-bar-compute", deltaCompute > 0 ? (deltaCompute / afterSafe) * 100 : 0, deltaCompute > 0 ? "bar-amber" : "bar-emerald");
            }

            const p6Limit = Math.max(1, Number(p.free_disks_limit || 2));
            const p6Used = Number(p.free_disks_used || 0);
            const diskSlotsNow = Number(p.total_disks_count || 0);
            setSub("ledger-sub-disk", deltaDisk === 0 ? ("P6 免额占用 " + p6Used + "/" + p6Limit + " 盘 · 豁免") : ("共 " + diskSlotsNow + " 盘 · 含超额/非免费盘"));
            setBar("ledger-bar-disk", deltaDisk > 0 ? Math.max(35, (deltaDisk / afterSafe) * 100) : (p6Used / p6Limit) * 100, deltaDisk > 0 ? "bar-amber" : "bar-emerald");

            setSub("ledger-sub-ip", p.total_ip_count > 0 ? ("共 " + p.total_ip_count + " 个公网 IPv4（占月耗 " + Math.round((p.ip_monthly / afterSafe) * 100) + "%）") : "纯内网或无 IPv4 费用");
            setBar("ledger-bar-ip", p.ip_monthly > 0 ? (p.ip_monthly / afterSafe) * 100 : 0, "bar-sky");

            const baseCap = Number(p.target_monthly_cap || 0);
            setSub("ledger-sub-existing", !baseCap ? "当前订阅已有月费及预留支出" : "占周期安全月限（" + money(baseCap) + "/月）" + Math.round((b.monthly_burn / Math.max(0.01, baseCap)) * 100) + "%");
            setBar("ledger-bar-existing", (b.monthly_burn / Math.max(0.01, baseCap)) * 100, "bar-indigo");

            let horizonPct = 0;
            let horizonCls = "bar-emerald";
            if (p.estimated_remaining > 0 && p.days_until_reset) {
                const cycleSpend = p.projected_at_reset == null ? p.daily_burn * p.days_until_reset : p.estimated_remaining - p.projected_at_reset;
                horizonPct = (cycleSpend / p.estimated_remaining) * 100;
                horizonCls = p.verdict === "danger" ? "bar-danger" : (p.verdict === "tight" ? "bar-amber" : "bar-emerald");
                setSub("ledger-sub-after", "剩余 " + p.days_until_reset + " 天预计用 " + money(cycleSpend) + " / 余额 " + money(p.estimated_remaining));
            } else {
                horizonPct = p.estimated_remaining > 0 ? Math.min(100, (p.monthly_burn / p.estimated_remaining) * 100) : 100;
                horizonCls = p.monthly_burn > p.estimated_remaining ? "bar-danger" : "bar-emerald";
                setSub("ledger-sub-after", "年化 12 个月约 " + money(p.monthly_burn * 12));
            }
            setBar("ledger-bar-after", horizonPct, horizonCls);

            // Structured bank-ledger audit lines instead of one cramped text wall
            if (auditListEl) {
                auditListEl.replaceChildren();
                const auditRows = [];
                auditRows.push({
                    icon: "bi-check-circle-fill text-success",
                    text: "单价核对：" + vm.rate_source + " " + cSym() + vm.hourly_rate + "/h" + (vm.is_free_sku ? (" · 本次抵扣 " + Math.round(p.free_hours_used - b.free_hours_used) + "h") : "")
                });
                if (p.total_ip_count > 0) {
                    const mo720 = (p.ip_monthly * 720 / 730).toFixed(2);
                    const mo730 = p.ip_monthly.toFixed(2);
                    auditRows.push({
                        icon: "bi-globe2 text-info",
                        text: p.total_ip_count + " 个 IPv4：730h 计 " + cSym() + mo730 + "/月（720h 口径约 " + cSym() + mo720 + "/月）"
                    });
                }
                if (currentOsFamily === "windows") {
                    auditRows.push({ icon: "bi-windows text-primary", text: "Linux 基准单价估算，Windows 实际可能含授权费" });
                }
                (p.warnings || []).forEach(w => auditRows.push({ icon: "bi-exclamation-triangle-fill text-warning", text: w }));
                auditRows.forEach(row => {
                    const div = document.createElement("div");
                    div.className = "quote-audit-row";
                    const ic = document.createElement("i");
                    ic.className = "bi " + row.icon + " mt-1 flex-shrink-0";
                    ic.setAttribute("aria-hidden", "true");
                    const sp = document.createElement("span");
                    sp.textContent = row.text;
                    div.append(ic, sp);
                    auditListEl.appendChild(div);
                });
                auditListEl.classList.toggle("d-none", auditRows.length === 0);
            }

            previewEl.textContent = (p.monthly_burn > p.estimated_remaining
                ? ("余额告急：月费 " + money(p.monthly_burn) + " 已超当前剩余 " + money(p.estimated_remaining) + "，约 " + (p.runway_days || "几") + " 天耗尽")
                : p.verdict_text);

            if (!didInitialInventorySync || p.unpriced_skus?.length) {
                previewEl.textContent = "仅包含已知费用，资源或单价不完整，无法确认月末余额。";
                cancelAnimationFrame(animState.vaultRaf);
                bankBalAfterEl.textContent = "待核对";
                vaultMeterRemainEl.style.width = vaultMeterDeductEl.style.width = "0%";
            }
            previewEl.classList.toggle("quote-danger", p.monthly_burn > p.estimated_remaining || p.verdict === "danger");
            const incomplete = !didInitialInventorySync || Boolean(p.unpriced_skus?.length);
            acceptQuote(key, money(deltaTotal), incomplete ? "待核对" : money(balAfterOneMonth), incomplete);
            const chimeSig = [sizeHiddenEl.value, countEl.value, diskEl.value, diskTypeEl.value, ipEl.checked, spotEl.checked, p.monthly_burn.toFixed(2)].join("|");
            if (chimeSig !== lastChimeSig) {
                lastChimeSig = chimeSig;
                playCoinChime();
            }
        } catch (error) {
            if (version === quoteVersion) {
                clearQuote();
                previewEl.textContent = "估算失败 · " + error.message;
                offerRetry("重试", updatePreview);
            }
        }
    }

    const scanBtn = document.getElementById("scan-all-allowed-btn");
    if (scanBtn) {
        function syncScanActiveRow(wrap) {
            if (!wrap) return;
            wrap.querySelectorAll("tr[data-loc]").forEach(tr => {
                tr.classList.toggle("is-active-loc", tr.dataset.loc === locEl.value);
            });
        }
        scanBtn.addEventListener("click", async function () {
            const wrap = document.getElementById("scan-matrix-wrap");
            setSyncBtnBusy(scanBtn, true);
            wrap.classList.remove("d-none");
            wrap.replaceChildren();
            const scanProg = createSyncProgress(wrap, [
                { at: 0, text: "校验区域策略与可扫目标列表…" },
                { at: 20, text: "首区探活并拉取核数与可用区配额…" },
                { at: 52, text: "并发扫描其余区域可开 SKU 与 Spot 备选…" },
                { at: 84, text: "汇总区域配额与可开机型总览矩阵…" }
            ], 22000);
            try {
                const res = await fetch(scanBtn.dataset.scanUrl, { headers: { "Accept": "application/json", "X-Expected-Subscription": form.elements.expected_subscription.value } });
                const data = await readPanelJson(res);
                if (!res.ok) throw new Error(data.error || "扫描失败");
                scanProg.finish("全区配额汇总完成", 0);
                wrap.replaceChildren();

                const card = document.createElement("div");
                card.className = "scan-matrix-card mt-2";

                const head = document.createElement("div");
                head.className = "scan-matrix-head";
                const titleWrap = document.createElement("div");
                titleWrap.className = "d-flex flex-wrap align-items-center gap-2";
                const titleEl = document.createElement("span");
                titleEl.className = "fw-semibold small text-dark";
                titleEl.innerHTML = '<i class="bi bi-grid-3x3-gap text-primary me-1" aria-hidden="true"></i>' +
                    (data.is_full_region ? "常用高性价比区域配额总览" : "允许区域配额与可开机型总览");
                const subEl = document.createElement("span");
                subEl.className = "small text-body-secondary";
                subEl.textContent = "配额与策略放行（非物理实时余量）· 点击切换 · 实测缺货会自动标黄";
                titleWrap.append(titleEl, subEl);

                const closeBtn = document.createElement("button");
                closeBtn.type = "button";
                closeBtn.className = "btn btn-sm btn-light border py-0 px-2 scan-matrix-close";
                closeBtn.textContent = "收起";
                closeBtn.addEventListener("click", () => wrap.classList.add("d-none"));
                head.append(titleWrap, closeBtn);
                card.appendChild(head);

                const scroll = document.createElement("div");
                scroll.className = "table-responsive";
                const table = document.createElement("table");
                table.className = "table align-middle mb-0 scan-matrix-table";

                const thead = document.createElement("thead");
                const headTr = document.createElement("tr");
                const headers = [
                    data.is_full_region ? "常用推荐区" : "策略允许区域",
                    "剩余核数",
                    ...(data.focus_skus || []).map(s => s.replace("Standard_", "")),
                    "其他 Spot / 备选"
                ];
                headers.forEach((hText, idx) => {
                    const th = document.createElement("th");
                    th.textContent = hText;
                    if (idx === headers.length - 1) th.className = "text-end";
                    headTr.appendChild(th);
                });
                thead.appendChild(headTr);
                table.appendChild(thead);

                const tbody = document.createElement("tbody");
                (data.regions || []).forEach(r => {
                    const tr = document.createElement("tr");
                    tr.dataset.loc = r.location;
                    if (r.location === locEl.value) tr.classList.add("is-active-loc");
                    if (!r.has_any) tr.classList.add("is-empty-region");

                    const tdLoc = document.createElement("td");
                    const locBtn = document.createElement("button");
                    locBtn.type = "button";
                    locBtn.className = "scan-loc-btn pick-scanned-loc";
                    locBtn.dataset.loc = r.location;
                    const locName = document.createElement("span");
                    locName.className = "scan-loc-name";
                    locName.textContent = r.label || r.location;
                    const locCode = document.createElement("code");
                    locCode.className = "scan-loc-code";
                    locCode.textContent = r.location;
                    locBtn.append(locName, locCode);
                    locBtn.addEventListener("click", function () {
                        locEl.value = r.location;
                        syncScanActiveRow(wrap);
                        runRegionCheck(false);
                    });
                    tdLoc.appendChild(locBtn);
                    tr.appendChild(tdLoc);

                    const tdCores = document.createElement("td");
                    const coresPill = document.createElement("span");
                    if (r.cores_remaining !== null && r.cores_remaining !== undefined) {
                        const cls = r.cores_remaining <= 0 ? "is-danger" : (r.cores_remaining < r.cores_limit ? "is-warn" : "is-ok");
                        coresPill.className = "scan-quota-pill " + cls;
                        coresPill.textContent = r.cores_remaining + " / " + r.cores_limit + " 核";
                    } else {
                        coresPill.className = "scan-quota-pill is-muted";
                        coresPill.textContent = "--";
                    }
                    tdCores.appendChild(coresPill);
                    tr.appendChild(tdCores);

                    (data.focus_skus || []).forEach(s => {
                        const tdSku = document.createElement("td");
                        const pill = document.createElement("span");
                        if (r.stock_missed_skus && r.stock_missed_skus[s]) {
                            pill.className = "scan-pill is-warn";
                            pill.title = "最近 2 小时内该区该机型实测报 AllocationFailed 容量不足";
                            pill.innerHTML = '<i class="bi bi-exclamation-triangle-fill" aria-hidden="true"></i> 近期缺货';
                        } else if (r.skus && r.skus[s]) {
                            pill.className = "scan-pill is-ok";
                            pill.title = "订阅配额与策略允许（实际能否抢到宿主机以开机瞬间为准）";
                            pill.innerHTML = '<i class="bi bi-check-circle-fill" aria-hidden="true"></i> 可开';
                        } else {
                            pill.className = "scan-pill is-muted";
                            pill.textContent = "受限";
                        }
                        tdSku.appendChild(pill);
                        tr.appendChild(tdSku);
                    });

                    const tdOther = document.createElement("td");
                    tdOther.className = "text-end";
                    const otherPill = document.createElement("span");
                    if (r.other_avail_count > 0) {
                        otherPill.className = "scan-pill is-spot";
                        otherPill.textContent = r.other_avail_count + " 款可开";
                    } else {
                        otherPill.className = "scan-pill is-muted";
                        otherPill.textContent = "—";
                    }
                    tdOther.appendChild(otherPill);
                    tr.appendChild(tdOther);

                    tr.addEventListener("click", function (e) {
                        if (e.target.closest("button")) return;
                        locEl.value = r.location;
                        syncScanActiveRow(wrap);
                        runRegionCheck(false);
                    });
                    tbody.appendChild(tr);
                });
                table.appendChild(tbody);
                scroll.appendChild(table);
                card.appendChild(scroll);
                wrap.appendChild(card);
                scannedRegions.clear();
                for (const region of data.regions || []) scannedRegions.add(region.location);
                if (scannedRegions.has(locEl.value)) runRegionCheck(false);
            } catch (err) {
                scanProg.fail(err.message || "扫描失败");
            } finally {
                setSyncBtnBusy(scanBtn, false);
            }
        });
    }

    document.querySelectorAll(".deploy-mode-tab").forEach(btn => {
        btn.addEventListener("click", function () { setActiveMode(btn.dataset.mode); });
    });

    otherSizeEl.addEventListener("change", function () {
        sizeHiddenEl.value = otherSizeEl.value;
        selectedByMode.other = otherSizeEl.value;
        const opt = otherSizeEl.options[otherSizeEl.selectedIndex];
        otherCardsEl.querySelectorAll(".sku-card").forEach(c => c.classList.toggle("is-selected", c.dataset.sku === otherSizeEl.value));
        syncArchAndImages(opt && opt.dataset ? opt.dataset.arch : "x64");
        updatePreview();
    });

    document.querySelectorAll(".series-filter-btn").forEach(btn => {
        btn.addEventListener("click", function () {
            const target = btn.dataset.target;
            const series = btn.dataset.series;
            document.querySelectorAll('.series-filter-btn[data-target="' + target + '"]').forEach(b => {
                const active = b.dataset.series === series;
                b.className = "btn series-filter-btn " + (active ? "btn-primary" : "btn-outline-secondary");
            });
            if (target === "spot") {
                spotSeriesFilter = series;
                renderSpotCards();
            } else {
                otherSeriesFilter = series;
                renderOtherCards();
            }
        });
    });

    if (spotSearchEl) spotSearchEl.addEventListener("input", renderSpotCards);
    if (otherSearchEl) otherSearchEl.addEventListener("input", renderOtherCards);

    document.querySelectorAll(".allowed-loc-pill").forEach(pill => {
        pill.addEventListener("click", function () {
            locEl.value = pill.dataset.location;
            runRegionCheck(false);
        });
    });

    document.querySelectorAll(".os-family-btn").forEach(btn => {
        btn.addEventListener("click", function () { applyOsFamilyFilter(btn.dataset.family); updatePreview(); });
    });

    document.querySelectorAll(".nsg-mode-radio").forEach(radio => {
        radio.addEventListener("change", () => {
            const customWrap = document.getElementById("nsg-custom-ports-wrap");
            if (customWrap) customWrap.classList.toggle("d-none", radio.value !== "custom");
        });
    });

    bindCardClicks();
    checkBtn.addEventListener("click", function () { runRegionCheck(true); });
    locEl.addEventListener("change", function () { runRegionCheck(false); });
    countEl.addEventListener("change", function () {
        renderFreeCards(lastCuratedSkus);
        renderSpotCards();
        renderOtherCards();
        updatePreview();
    });
    const syncExistingVmsBtn = document.getElementById("sync-existing-vms-btn");
    const existingVmsPanelEl = document.getElementById("existing-vms-panel");
    const existingVmsSyncStatusEl = document.getElementById("existing-vms-sync-status");
    const existingVmsProgressEl = document.getElementById("existing-vms-progress");
    if (syncExistingVmsBtn && existingVmsPanelEl) {
        syncExistingVmsBtn.addEventListener("click", async function () {
            const syncUrl = existingVmsPanelEl.dataset.syncUrl;
            if (!syncUrl) return;
            setSyncBtnBusy(syncExistingVmsBtn, true);
            if (existingVmsSyncStatusEl) {
                existingVmsSyncStatusEl.dataset.manualMsg = "1";
                existingVmsSyncStatusEl.textContent = "正在同步现存实例与单价…";
            }
            const vmProg = createSyncProgress(existingVmsProgressEl, [
                { at: 0, text: "拉取订阅下现存 VM 与运行状态…" },
                { at: 35, text: "盘点 64G P6 系统盘与公网 IPv4 占用…" },
                { at: 70, text: "核对各机型 750h 免费计算池与剩余赠金…" }
            ], 9000);
            try {
                const res = await fetch(syncUrl, { cache: "no-store", headers: { "Accept": "application/json" } });
                const data = await readPanelJson(res);
                if (!res.ok) throw new Error(data.error || "同步失败");
                const acc = (data.accounts || []).find(item => String(item.credential_id) === form.dataset.credentialId);
                if (acc?.error) throw new Error(acc.error);
                if (!acc?.analysis) throw new Error("未获取到当前订阅的资源清单，请刷新页面。");
                if (acc && acc.analysis) {
                    const a = acc.analysis;
                    const liveVms = (a.vm_breakdown || []).filter(v => !v.simulated).map(v => ({
                        name: v.name,
                        location: v.location,
                        sku: v.sku,
                        power_state: v.power_state,
                        ip_count: v.ip_count || 0,
                        ip_monthly_cost: v.ip_monthly_cost || 0,
                        monthly_compute_cost: v.monthly_compute_cost || 0,
                        free_hours_covered: v.free_hours_covered || 0,
                        rate_source: v.rate_source || ""
                    }));
                    regionBudget = {
                        ...(regionBudget || {}),
                        hours_by_sku: a.hours_by_sku || {},
                        hours_per_sku: a.hours_per_sku ?? 750,
                        free_disks_used: a.free_disks_used ?? 0,
                        free_disks_limit: a.free_disks_limit ?? 2,
                        total_ip_count: a.total_ip_count ?? 0,
                        inventory_complete: !a.incomplete,
                        existing_vms: liveVms
                    };
                    renderExistingVmsPanel(regionBudget);
                    if (lastCuratedSkus.length) renderFreeCards(lastCuratedSkus);
                }
                if (existingVmsSyncStatusEl) existingVmsSyncStatusEl.textContent = acc.analysis.incomplete ? "资源同步不完整，请核实占用" : "已同步最新现存实例";
                vmProg.finish(acc.analysis.incomplete ? "部分资源读取受限" : "已完成现存实例与免费池核对", 1400);
                didInitialInventorySync = !acc.analysis.incomplete;
                runRegionCheck(false);
            } catch (err) {
                if (existingVmsSyncStatusEl) existingVmsSyncStatusEl.textContent = err.message || "同步受限，请稍后再试";
                vmProg.fail(err.message || "同步失败");
            } finally {
                setSyncBtnBusy(syncExistingVmsBtn, false);
            }
        });
    }
    spotEl.addEventListener("change", () => {
        otherSpot = spotEl.checked;
        renderOtherCards();
        updatePreview();
    });
    [osEl, diskEl, diskTypeEl, ipEl, ipv6El].filter(Boolean).forEach(el => el.addEventListener("change", updatePreview));

    const receiptDrawerEl = document.getElementById("bank-receipt-drawer");
    const receiptPaperEl = document.getElementById("bank-receipt-paper");
    const receiptItemsEl = document.getElementById("receipt-items");
    const receiptSerialEl = document.getElementById("receipt-serial-line");
    const receiptVmsLinkEl = document.getElementById("receipt-vms-link");
    const receiptLogsLinkEl = document.getElementById("receipt-logs-link");
    const receiptCloseBtn = document.getElementById("receipt-close-btn");
    const receiptBindingStripEl = document.getElementById("receipt-binding-strip");
    const receiptRetentionNoteEl = document.getElementById("receipt-retention-note");
    const receiptReprintBtn = document.getElementById("receipt-reprint-btn");
    const recentReceiptsPanelEl = document.getElementById("recent-receipts-panel");
    const recentReceiptsListEl = document.getElementById("recent-receipts-list");
    const recentReceiptsJsonEl = document.getElementById("recent-receipts-json");
    const quoteMonthlyHiddenEl = document.getElementById("quote-monthly-hidden");
    const balanceAfterHiddenEl = document.getElementById("balance-after-hidden");
    const activePollTimers = [];
    const activePrintTimers = [];
    let currentReceiptsRendered = [];
    let currentLogsUrl = "";
    let currentVmsUrl = "";
    let activeOpenLogId = null;

    let recentReceiptsStore = [];
    if (recentReceiptsJsonEl) {
        try {
            const parsed = JSON.parse(recentReceiptsJsonEl.textContent || "[]");
            if (Array.isArray(parsed)) recentReceiptsStore = parsed;
        } catch {}
    }

    function stopReceiptPolls() {
        while (activePollTimers.length) {
            clearTimeout(activePollTimers.pop());
        }
        while (activePrintTimers.length) {
            clearTimeout(activePrintTimers.pop());
        }
    }

    function playPrintTickSound() {
        if (coinAudio && typeof coinAudio.playPrintTick === "function") {
            coinAudio.playPrintTick();
        }
    }

    function playPrintFinishSound() {
        if (coinAudio && typeof coinAudio.playPrintFinish === "function") {
            coinAudio.playPrintFinish();
        } else {
            playCoinChime();
        }
    }

    function upsertRecentReceipt(patch) {
        if (!patch || !patch.log_id) return;
        const idx = recentReceiptsStore.findIndex(item => item && item.log_id === patch.log_id);
        if (idx >= 0) {
            recentReceiptsStore[idx] = Object.assign({}, recentReceiptsStore[idx], patch);
        } else {
            recentReceiptsStore.unshift(Object.assign({}, patch));
            if (recentReceiptsStore.length > 12) recentReceiptsStore.length = 12;
        }
        renderRecentReceiptsBar();
    }

    function renderRecentReceiptsBar() {
        if (!recentReceiptsPanelEl || !recentReceiptsListEl) return;
        recentReceiptsListEl.replaceChildren();
        if (!recentReceiptsStore.length) {
            recentReceiptsPanelEl.classList.add("d-none");
            return;
        }
        recentReceiptsPanelEl.classList.remove("d-none");
        recentReceiptsStore.slice(0, 8).forEach(r => {
            const btn = document.createElement("button");
            btn.type = "button";
            const statusCls = r.status === "成功" ? "is-ok" : (r.status === "失败" ? "is-fail" : "");
            btn.className = "recent-receipt-chip " + statusCls + (activeOpenLogId === r.log_id ? " is-active" : "");
            const dot = document.createElement("span");
            dot.className = "recent-receipt-dot";
            const ipBadge = r.ipv4 || r.ipv6 || r.status || "排队中";
            const remDaysTxt = r.remaining_days ? (" · 剩" + r.remaining_days + "天") : "";
            const txt = document.createElement("span");
            txt.textContent = "#" + r.log_id + " · " + r.name + " · " + ipBadge + remDaysTxt;
            btn.title = "点击查看 / 追踪「" + r.name + "」出票凭条（7天保留" + (r.expires_at ? ("，将于 " + r.expires_at + " 自动删除") : "") + "）";
            btn.append(dot, txt);
            btn.addEventListener("click", () => {
                renderBankReceipts([r], r.logs_url || currentLogsUrl, r.vms_url || currentVmsUrl, { animatePrint: true });
            });
            recentReceiptsListEl.appendChild(btn);
        });
    }

    function copyReceiptValue(btn, text) {
        if (!text) return;
        const done = () => {
            const orig = btn.textContent;
            btn.textContent = "已复制";
            setTimeout(() => { btn.textContent = orig; }, 1200);
        };
        if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(text).then(done).catch(() => {});
        }
    }

    function makeCopyBtn(label, valueGetter) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "receipt-copy-btn";
        btn.textContent = label;
        btn.addEventListener("click", () => {
            const val = typeof valueGetter === "function" ? valueGetter() : valueGetter;
            copyReceiptValue(btn, val);
        });
        return btn;
    }

    function makeReceiptRow(label, valNodeOrText) {
        const row = document.createElement("div");
        row.className = "receipt-row";
        const k = document.createElement("span");
        k.className = "receipt-k";
        k.textContent = label;
        const v = document.createElement("span");
        v.className = "receipt-v";
        if (typeof valNodeOrText === "string") v.textContent = valNodeOrText;
        else v.appendChild(valNodeOrText);
        row.append(k, v);
        return row;
    }

    function renderBankReceipts(receipts, logsUrl, vmsUrl, opts) {
        if (!receiptDrawerEl || !receiptItemsEl || !Array.isArray(receipts) || !receipts.length) return;
        const animatePrint = !(opts && opts.animatePrint === false) && !reducedMotion.matches;
        stopReceiptPolls();
        receiptItemsEl.replaceChildren();
        currentReceiptsRendered = receipts.map(r => Object.assign({}, r));
        currentLogsUrl = logsUrl || receipts[0].logs_url || "";
        currentVmsUrl = vmsUrl || receipts[0].vms_url || "";
        activeOpenLogId = receipts[0].log_id || null;

        const firstTime = receipts[0].created_at || new Date().toLocaleTimeString("zh-CN", { hour12: false });
        const ids = receipts.map(r => "#" + r.log_id).join(" / ");
        if (receiptSerialEl) receiptSerialEl.textContent = "回执 " + ids + " · " + firstTime;
        if (receiptLogsLinkEl && currentLogsUrl) receiptLogsLinkEl.href = currentLogsUrl;
        if (receiptVmsLinkEl && currentVmsUrl) receiptVmsLinkEl.href = currentVmsUrl;

        const diskNames = { Premium_LRS: "P6 SSD", StandardSSD_LRS: "标准 SSD", Standard_LRS: "HDD" };
        const quoteSnapDefault = field("total") ? field("total").textContent : "—";
        const balSnapDefault = bankBalAfterEl ? bankBalAfterEl.textContent : "—";
        const accOptText = (accSelect && accSelect.selectedIndex >= 0 && accSelect.options[accSelect.selectedIndex])
            ? accSelect.options[accSelect.selectedIndex].textContent.trim()
            : "";
        const subNameText = receipts[0].subscription_account || accOptText || "当前订阅";
        const subIdShort = receipts[0].subscription_id ? String(receipts[0].subscription_id).slice(0, 8) + "…" : "";

        const updateBindingStrip = (state, msg) => {
            if (!receiptBindingStripEl) return;
            receiptBindingStripEl.className = "receipt-binding-strip" + (state === "warn" ? " is-warn" : (state === "fail" ? " is-fail" : ""));
            receiptBindingStripEl.textContent = msg;
            receiptBindingStripEl.classList.remove("d-none");
        };
        if (receipts.some(r => r.status === "失败")) {
            updateBindingStrip("fail", "绑定核验：归属「" + subNameText + (subIdShort ? " (" + subIdShort + ")" : "") + "」· 部署未完成，请核查下方流水与清理建议");
        } else if (receipts.every(r => r.status === "成功")) {
            updateBindingStrip("ok", "绑定核验：已绑定订阅「" + subNameText + (subIdShort ? " (" + subIdShort + ")" : "") + "」· 凭据与账单流水可随时在本页找回");
        } else {
            updateBindingStrip("warn", "绑定核验：已锁定订阅「" + subNameText + (subIdShort ? " (" + subIdShort + ")" : "") + "」· 正实时追踪建组、IP 分配与 VM 上线进度");
        }

        // Line-by-line thermal printer feed queue ("出一条慢慢打印" + RE4 typewriter sound)
        let nextPrintAtMs = Date.now();
        const stepIntervalMs = 240;
        function schedulePrintLine(el, onReveal, forceSlow) {
            if (!el) return;
            el.classList.add("receipt-print-line");
            if (!animatePrint && !forceSlow) {
                el.classList.remove("receipt-line-hidden");
                if (typeof onReveal === "function") onReveal();
                return;
            }
            el.classList.add("receipt-line-hidden");
            const nowTs = Date.now();
            const startAt = Math.max(nowTs, nextPrintAtMs);
            nextPrintAtMs = startAt + stepIntervalMs;
            const delay = Math.max(0, startAt - nowTs);
            const timerId = setTimeout(() => {
                el.classList.remove("receipt-line-hidden");
                el.classList.add("receipt-line-feeding");
                playPrintTickSound();
                if (typeof onReveal === "function") onReveal();
            }, delay);
            activePrintTimers.push(timerId);
        }

        if (receiptBindingStripEl) {
            schedulePrintLine(receiptBindingStripEl);
        }

        receipts.forEach(r => {
            upsertRecentReceipt(r);
            const block = document.createElement("div");
            block.className = "receipt-vm-block";

            const statusBadge = document.createElement("span");
            statusBadge.className = "badge " + (r.status === "成功" ? "text-bg-success" : (r.status === "失败" ? "text-bg-danger" : "text-bg-warning text-dark"));
            statusBadge.textContent = r.status || "排队中";

            const rgTarget = r.resource_group || r.name;
            const headRow = makeReceiptRow("主机 / 组名", r.name + " (" + rgTarget + ") ");
            headRow.querySelector(".receipt-v").appendChild(statusBadge);
            block.appendChild(headRow);
            schedulePrintLine(headRow);

            const specLine = [
                r.location,
                String(r.size || "").replace("Standard_", ""),
                r.disk_gb + "G " + (diskNames[r.disk_type] || r.disk_type),
                r.use_spot ? "Spot" : "按需"
            ].join(" · ");
            const specRow = makeReceiptRow("实例参数", specLine);
            const osRow = makeReceiptRow("系统镜像", r.os_label || r.os);
            const portRow = makeReceiptRow("入站端口", r.nsg_ports || "默认");
            const qText = r.quote_monthly || quoteSnapDefault;
            const bText = r.balance_after || balSnapDefault;
            const feeRow = makeReceiptRow("本次月费", qText + "（" + bText + "）");
            block.append(specRow, osRow, portRow, feeRow);
            [specRow, osRow, portRow, feeRow].forEach(el => schedulePrintLine(el));

            const ipValSpan = document.createElement("span");
            let currentIp = r.ipv4 || r.ipv6 || "";
            if (!r.with_public_ip && !r.with_ipv6) {
                ipValSpan.textContent = "未启用公网 IP";
            } else if (currentIp) {
                const ipsInit = [r.ipv4, r.ipv6].filter(Boolean);
                const ipTag = document.createElement("span");
                ipTag.className = "receipt-ip-highlight";
                ipTag.textContent = ipsInit.join(" / ");
                ipValSpan.append(ipTag, " ", makeCopyBtn("复制 IP", () => currentIp));
            } else {
                ipValSpan.textContent = "正在建组建网并向 Azure 申请 IP…";
            }
            const ipRow = makeReceiptRow("公网 IP", ipValSpan);
            block.appendChild(ipRow);
            schedulePrintLine(ipRow);

            const userBox = document.createElement("div");
            userBox.className = "receipt-secret-box";
            const userVal = document.createElement("span");
            userVal.className = "receipt-secret-val";
            userVal.textContent = "账号: " + r.username;
            userBox.append(userVal, makeCopyBtn("复制账号", r.username));
            block.appendChild(userBox);
            schedulePrintLine(userBox);

            const pwBox = document.createElement("div");
            pwBox.className = "receipt-secret-box";
            const pwVal = document.createElement("span");
            pwVal.className = "receipt-secret-val";
            pwVal.textContent = "密码: " + (r.password || "已加密保存");
            if (r.password) {
                pwBox.append(pwVal, makeCopyBtn("复制密码", r.password));
            } else {
                const reveal = document.createElement("button");
                reveal.type = "button";
                reveal.className = "btn btn-sm btn-outline-secondary";
                reveal.textContent = "验证后查看";
                reveal.addEventListener("click", async () => {
                    const mode = form.dataset.authMode || "none";
                    if (!window.AzureSecurity) return;
                    reveal.disabled = true;
                    try {
                        const subId = form.elements.expected_subscription ? form.elements.expected_subscription.value : "";
                        const token = await window.AzureSecurity.promptAuth({
                            action: "view_receipt",
                            credential_id: Number(form.dataset.credentialId || 0),
                            subscription_id: subId,
                            resource: "receipt:" + r.log_id,
                            summary: (document.documentElement.lang === "en" ? "View password · " : "查看实例密码 · ") + r.name,
                            params: { subscription_id: subId },
                            mode,
                            needPassword: mode !== "passkey",
                            needOtp: mode === "totp"
                        });
                        const data = new FormData();
                        data.set("expected_subscription", subId);
                        data.set("grant_token", token);
                        const response = await fetch("/account/" + form.dataset.credentialId + "/receipt/" + r.log_id + "/password", {
                            method: "POST", headers: { "X-CSRFToken": csrfHeader, "Accept": "application/json" }, body: data
                        });
                        if (response.status === 429) throw new Error("验证次数过多，已锁定");
                        const result = await readPanelJson(response);
                        if (!response.ok || !result.password) throw new Error(result.error || "凭条不可用");
                        const copy = makeCopyBtn("复制密码", result.password);
                        pwVal.textContent = result.password;
                        reveal.replaceWith(copy);
                        setTimeout(() => {
                            pwVal.textContent = "已加密保存";
                            copy.replaceWith(reveal);
                        }, 30000);
                    } catch (error) {
                        if (previewEl && error?.message !== "已取消验证") previewEl.textContent = error.message || "验证未完成";
                    } finally {
                        reveal.disabled = false;
                    }
                });
                pwBox.append(pwVal, reveal);
            }
            block.appendChild(pwBox);
            schedulePrintLine(pwBox);

            // Live Azure progression print area ("边下发边逐条打出来")
            const liveLogBox = document.createElement("div");
            liveLogBox.className = "receipt-live-log";
            const liveLogTitle = document.createElement("div");
            liveLogTitle.className = "receipt-live-title";
            liveLogTitle.textContent = "出票绑定流水（Azure 实时反馈）";
            liveLogBox.appendChild(liveLogTitle);
            block.appendChild(liveLogBox);
            schedulePrintLine(liveLogBox);

            const seenStepKeys = new Set();
            let ipSoundPlayed = Boolean(currentIp);
            let completionSoundPlayed = Boolean(r.status === "成功");

            function appendLiveStep(stepObj, slowFeed) {
                if (!stepObj) return;
                const sStage = String(stepObj.stage || stepObj.note || "");
                const sNote = String(stepObj.note || "");
                const sStatus = String(stepObj.status || "ok");
                const dedupKey = sStatus + "|" + sStage + "|" + (sStage === sNote ? "" : sNote);
                if (seenStepKeys.has(dedupKey)) return;
                seenStepKeys.add(dedupKey);

                const line = document.createElement("div");
                line.className = "receipt-step-line" + (sStatus === "fail" ? " is-fail" : "");
                const mark = document.createElement("span");
                mark.className = "receipt-step-mark";
                mark.textContent = sStatus === "ok" ? "[√]" : (sStatus === "fail" ? "[!]" : "[…]");
                const msg = document.createElement("span");
                msg.className = "flex-grow-1";
                msg.textContent = sNote && sNote !== sStage && !sNote.startsWith("rg_") && !sNote.startsWith("vnet_") && !sNote.startsWith("ip_") && !sNote.startsWith("nic_") && !sNote.startsWith("vm_")
                    ? sStage + "：" + sNote
                    : sStage;
                line.append(mark, msg);
                if (stepObj.at) {
                    const tm = document.createElement("span");
                    tm.className = "receipt-step-time";
                    tm.textContent = String(stepObj.at).slice(-8);
                    line.appendChild(tm);
                }
                liveLogBox.appendChild(line);
                if (slowFeed) {
                    schedulePrintLine(line, null, true);
                }
            }

            if (Array.isArray(r.steps) && r.steps.length) {
                r.steps.forEach(st => appendLiveStep(st, animatePrint));
            } else {
                appendLiveStep({ stage: "订单入队：已生成凭据与账单预占，等待建组", status: "running" }, animatePrint);
            }

            const hint = document.createElement("div");
            hint.className = "receipt-root-hint";
            function refreshSshHint(ipText) {
                hint.replaceChildren();
                if (r.os_family === "windows") {
                    hint.textContent = "Windows 管理员凭据同上；如改密请登录后在系统内修改。";
                } else if (ipText) {
                    const sshCmd = "ssh " + r.username + "@" + ipText;
                    const cmdText = document.createElement("span");
                    cmdText.textContent = sshCmd + " · 登录后执行 sudo -i 切 root ";
                    hint.append(cmdText, makeCopyBtn("复制 SSH", sshCmd));
                } else {
                    hint.textContent = "Azure 禁用直出 root，SSH 登录后执行 sudo -i 或 sudo passwd root 即可。";
                }
            }
            refreshSshHint(currentIp);
            block.appendChild(hint);
            schedulePrintLine(hint, () => {
                if (animatePrint && r.status === "成功") {
                    activePrintTimers.push(setTimeout(playPrintFinishSound, 140));
                }
            });

            receiptItemsEl.appendChild(block);

            const applyReceiptStatus = sdata => {
                statusBadge.textContent = sdata.status || "处理中";
                const ips = [];
                if (sdata.ipv4) ips.push(sdata.ipv4);
                if (sdata.ipv6) ips.push(sdata.ipv6);
                const detectedIp = sdata.ipv4 || sdata.ipv6 || "";

                if (Array.isArray(sdata.steps)) {
                    sdata.steps.forEach(st => appendLiveStep(st, !reducedMotion.matches));
                }

                // Early IP reveal! As soon as Azure allocates Public IP before VM boots
                if (ips.length && detectedIp !== currentIp) {
                    currentIp = detectedIp;
                    ipValSpan.replaceChildren();
                    const ipTag = document.createElement("span");
                    ipTag.className = "receipt-ip-highlight";
                    ipTag.textContent = ips.join(" / ");
                    ipValSpan.append(ipTag, " ", makeCopyBtn("复制 IP", () => currentIp));
                    ipRow.classList.remove("receipt-line-feeding");
                    void ipRow.offsetWidth;
                    ipRow.classList.add("receipt-line-feeding");
                    refreshSshHint(currentIp);
                    if (!ipSoundPlayed) {
                        ipSoundPlayed = true;
                        playPrintTickSound();
                    }
                } else if (!ips.length && sdata.live_note && !sdata.finished) {
                    ipValSpan.textContent = sdata.live_note;
                }

                upsertRecentReceipt({
                    log_id: r.log_id,
                    status: sdata.status || r.status,
                    ipv4: sdata.ipv4 || r.ipv4 || "",
                    ipv6: sdata.ipv6 || r.ipv6 || "",
                    live_stage: sdata.live_stage || "",
                    live_note: sdata.live_note || "",
                    steps: sdata.steps || r.steps || [],
                    finished: Boolean(sdata.finished),
                    error: sdata.error || "",
                    auto_cleaned: Boolean(sdata.auto_cleaned)
                });

                if (sdata.finished) {
                    if (sdata.status === "成功") {
                        statusBadge.className = "badge text-bg-success";
                        updateBindingStrip("ok", "绑定核验：已绑定订阅「" + subNameText + (subIdShort ? " (" + subIdShort + ")" : "") + "」· 公网 IP 与凭据已落库可查");
                        if (!ips.length && (r.with_public_ip || r.with_ipv6)) {
                            ipValSpan.textContent = "已就绪（请到实例列表查看）";
                        }
                        if (!completionSoundPlayed) {
                            completionSoundPlayed = true;
                            playPrintFinishSound();
                        }
                    } else {
                        statusBadge.className = "badge text-bg-danger";
                        updateBindingStrip("fail", "绑定核验：订阅「" + subNameText + "」部署未完成 · " + (sdata.auto_cleaned ? "已自动回收新建资源组与公网 IP" : "请查看任务日志，并在实例管理中核对资源归属和费用"));
                        ipValSpan.textContent = sdata.error ? sdata.error.slice(0, 96) : "部署未完成";
                        hint.replaceChildren();
                        if (sdata.auto_cleaned) {
                            const okMsg = document.createElement("div");
                            okMsg.textContent = "已自动回收本次新建的资源组与 IP，未造成多余占费。";
                            hint.appendChild(okMsg);
                        }
                        if (sdata.error && /AllocationFailed|sufficient capacity|SkuNotAvailable/i.test(sdata.error)) {
                            runRegionCheck(false);
                        }
                    }
                    return true;
                }
                return false;
            };

            if (r.mock_demo) {
                activePollTimers.push(setTimeout(() => applyReceiptStatus({ status: "执行中", finished: false }), 900));
                activePollTimers.push(setTimeout(() => applyReceiptStatus({
                    status: "成功",
                    finished: true,
                    ipv4: r.with_public_ip ? r.mock_ipv4 : "",
                    ipv6: r.with_ipv6 ? r.mock_ipv6 : ""
                }), 2200));
            } else if (r.status_url && !r.finished) {
                let attempts = 0;
                const poll = async () => {
                    attempts += 1;
                    try {
                        const sr = await fetch(r.status_url, { headers: { "Accept": "application/json" } });
                        if (sr.ok) {
                            const sdata = await readPanelJson(sr);
                            if (applyReceiptStatus(sdata)) return;
                        }
                    } catch {}
                    if (attempts < 90 && !receiptDrawerEl.classList.contains("d-none")) {
                        const delay = attempts <= 15 ? 1200 : 2500;
                        activePollTimers.push(setTimeout(poll, delay));
                    }
                };
                activePollTimers.push(setTimeout(poll, 1200));
            }
        });

        if (receiptRetentionNoteEl) {
            const expAt = receipts[0].expires_at ? ("（预计 " + receipts[0].expires_at + " 到期销毁）") : "";
            receiptRetentionNoteEl.textContent = "请妥善保存，本打印单将在七天后自动删除" + expAt + "。";
            receiptRetentionNoteEl.classList.remove("d-none");
            schedulePrintLine(receiptRetentionNoteEl);
        }
        renderRecentReceiptsBar();
        receiptDrawerEl.classList.remove("d-none");
        if (receiptPaperEl) {
            receiptPaperEl.style.animation = "none";
            void receiptPaperEl.offsetWidth;
            receiptPaperEl.style.animation = "";
        }
        receiptDrawerEl.scrollIntoView({ behavior: reducedMotion.matches ? "auto" : "smooth", block: "nearest" });
    }

    if (receiptReprintBtn) {
        receiptReprintBtn.addEventListener("click", () => {
            if (!currentReceiptsRendered.length) return;
            renderBankReceipts(currentReceiptsRendered, currentLogsUrl, currentVmsUrl, { animatePrint: true });
        });
    }

    if (receiptCloseBtn && receiptDrawerEl) {
        receiptCloseBtn.addEventListener("click", () => {
            stopReceiptPolls();
            receiptDrawerEl.classList.add("d-none");
            activeOpenLogId = null;
            renderRecentReceiptsBar();
        });
    }

    form.addEventListener("submit", async function (e) {
        e.preventDefault();
        if (submitting) return;
        if (!activeQuote || activeQuote.key !== quoteKey() || updateCoreQuotaGuard()) {
            updatePreview();
            return;
        }
        if (activeQuote.incomplete && !window.confirm(document.documentElement.lang.startsWith("en")
            ? "Some prices or resources are missing. Actual charges may exceed this estimate. Continue?"
            : "单价或资源清单不完整，实际费用可能高于估算。继续创建吗？")) return;
        const hpThreshold = Number(form.dataset.highPriceThreshold || 50);
        const estNumMatch = String(activeQuote.total || "").replace(/,/g, "").match(/([0-9]+(?:\.[0-9]+)?)/);
        const estMonthly = estNumMatch ? Number(estNumMatch[1]) : 0;
        if (hpThreshold > 0 && estMonthly >= hpThreshold && !window.confirm(document.documentElement.lang.startsWith("en")
            ? ("High-price estimate (" + activeQuote.total + ") meets or exceeds your threshold (" + hpThreshold.toFixed(2) + "/mo). Continue?")
            : ("高价机型提醒：预估月费（" + activeQuote.total + "）已达到或超过阈值（" + hpThreshold.toFixed(2) + "/月）。确认继续创建吗？"))) return;
        submitting = true;
        if (quoteMonthlyHiddenEl) quoteMonthlyHiddenEl.value = activeQuote.total;
        if (balanceAfterHiddenEl) balanceAfterHiddenEl.value = activeQuote.balance;
        const submitBtn = form.querySelector('button[type="submit"]');
        const origHtml = submitBtn ? submitBtn.innerHTML : "";
        if (submitBtn) {
            submitBtn.disabled = true;
            submitBtn.innerHTML = '<span class="spinner-border spinner-border-sm me-2" aria-hidden="true"></span>正在提交开机任务…';
        }
        try {
            let formData = new FormData(form);
            let res = await fetch(form.action, {
                method: "POST",
                headers: {
                    "Accept": "application/json",
                    "X-Requested-With": "fetch",
                    "X-CSRFToken": csrfHeader
                },
                body: formData
            });
            let data = await readPanelJson(res);
            if (res.status === 403 && data.auth_required && window.AzureSecurity) {
                const subId = form.elements.expected_subscription ? form.elements.expected_subscription.value : "";
                const mode = data.auth_mode || "none";
                const grantParams = (data.grant_params && typeof data.grant_params === "object") ? data.grant_params : {};
                const authorize = mode === "passkey" ? window.AzureSecurity.requestGrant : window.AzureSecurity.promptAuth;
                const token = await authorize({
                    action: "create_vm",
                    credential_id: Number(form.dataset.credentialId || 0),
                    subscription_id: subId,
                    resource: "vm_create",
                    params: grantParams,
                    summary: [grantParams.names?.join(", "), grantParams.location, grantParams.size].filter(Boolean).join(" · "),
                    mode,
                    needPassword: mode === "none",
                    needOtp: mode === "totp"
                });
                // Keep the exact request the administrator just approved.
                formData.set("grant_token", token);
                res = await fetch(form.action, {
                    method: "POST",
                    headers: {
                        "Accept": "application/json",
                        "X-Requested-With": "fetch",
                        "X-CSRFToken": csrfHeader
                    },
                    body: formData
                });
                data = await readPanelJson(res);
            }
            if (!res.ok || !data.ok) {
                if (Array.isArray(data.partial_receipts) && data.partial_receipts.length) {
                    renderBankReceipts(data.partial_receipts, data.logs_url, data.vms_url, { animatePrint: true });
                }
                previewEl.textContent = data.error || "提交失败，请检查表单参数或稍后重试。";
                previewEl.classList.add("quote-danger");
                return;
            }
            playCoinChime();
            if (!data.receipts?.length && data.logs_url) {
                window.location.assign(data.logs_url);
                return;
            }
            renderBankReceipts(data.receipts || [], data.logs_url, data.vms_url, { animatePrint: true });
        } catch (err) {
            if (err.name === "AbortError") {
                previewEl.textContent = document.documentElement.lang === "en" ? "Cancelled. No VM was submitted." : "已取消，未提交开机任务。";
                return;
            }
            previewEl.textContent = "提交请求异常：" + (err && err.message ? err.message : "网络错误");
            previewEl.classList.add("quote-danger");
        } finally {
            if (submitBtn) {
                submitBtn.innerHTML = origHtml;
                submitting = false;
                submitBtn.disabled = !activeQuote || activeQuote.key !== quoteKey() || updateCoreQuotaGuard();
            }
        }
    });

    renderRecentReceiptsBar();
    const openReceiptRaw = quotePreviewBox ? (quotePreviewBox.dataset.openReceiptId || "") : "";
    if (openReceiptRaw) {
        const match = recentReceiptsStore.find(item => String(item.log_id) === String(openReceiptRaw));
        if (match) {
            renderBankReceipts([match], match.logs_url || "", match.vms_url || "", { animatePrint: false });
        } else if (previewEl) {
            previewEl.textContent = "提示：任务 #" + openReceiptRaw + " 的打印单已超过 7 天保留期并自动删除，可在「操作日志」查看基础运行记录。";
        }
    }

    applyOsFamilyFilter(currentOsFamily);
    updateWarningsAndBadges();
    runRegionCheck(false);
});
