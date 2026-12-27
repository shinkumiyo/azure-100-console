'use strict';

(function () {
    const accountSummaries = new Map();
    const CURRENCY_SYMBOLS = {
        USD: '$', GBP: '£', EUR: '€', CAD: 'CA$', AUD: 'A$', JPY: '¥', HKD: 'HK$', SGD: 'S$', CNY: '¥'
    };
    function currCode(a, fallback) {
        return String((a && a.currency) || fallback || 'USD').toUpperCase();
    }
    function currSym(code) {
        const c = String(code || 'USD').toUpperCase();
        return CURRENCY_SYMBOLS[c] || (c + ' ');
    }
    function fmtCurr(amount, code, digits) {
        const d = digits == null ? 2 : digits;
        return currSym(code) + Number(amount || 0).toFixed(d);
    }
    function formatGroupedTotals(byCurrency, suffix) {
        const entries = Object.entries(byCurrency).filter(([, v]) => Number.isFinite(v));
        if (!entries.length) return '—';
        entries.sort(([a], [b]) => (a === 'USD' ? -1 : b === 'USD' ? 1 : a.localeCompare(b)));
        return entries.map(([c, v]) => fmtCurr(v, c) + (suffix || '')).join(' + ');
    }

    function updateGlobalKpis() {
        let totalVms = 0;
        let runningVms = 0;
        const creditByCurr = {};
        const dailyByCurr = {};
        const monthlyByCurr = {};
        let confirmedCount = 0;
        let warningSubs = 0;
        let loadedCount = accountSummaries.size;

        for (const item of accountSummaries.values()) {
            const a = item.analysis || {};
            const c = currCode(a, item.currency);
            totalVms += Number(item.vmCount || 0);
            runningVms += Number(a.running_vm_count || 0);
            if (a.balance_confirmed && Number.isFinite(a.estimated_remaining)) {
                creditByCurr[c] = (creditByCurr[c] || 0) + Number(a.estimated_remaining);
                confirmedCount++;
            }
            dailyByCurr[c] = (dailyByCurr[c] || 0) + Number(a.daily_burn || 0);
            monthlyByCurr[c] = (monthlyByCurr[c] || 0) + Number(a.monthly_burn || 0);
            if ((a.warnings && a.warnings.length > 0) || a.verdict === 'danger') {
                warningSubs += 1;
            }
        }

        const totalSubs = document.querySelectorAll('.fleet-account-card').length;
        const kpiSubs = document.getElementById('kpi-subs-vms');
        const kpiVmsDetail = document.getElementById('kpi-vms-detail');
        const kpiCredit = document.getElementById('kpi-total-credit');
        const kpiBurn = document.getElementById('kpi-total-burn');
        const kpiMonthly = document.getElementById('kpi-total-monthly');
        const kpiWarn = document.getElementById('kpi-warnings-count');
        const kpiWarnSub = document.getElementById('kpi-warnings-sub');

        if (!kpiSubs) return;
        kpiSubs.textContent = totalSubs + ' 个订阅 · ' + (loadedCount ? runningVms : '—') + ' 台在线';
        kpiVmsDetail.textContent = '已加载 ' + loadedCount + '/' + totalSubs + ' 个订阅 · 共 ' + totalVms + ' 台 VPS';
        const breakdownEl = document.getElementById('kpi-balance-breakdown');
        if (breakdownEl && loadedCount) {
            for (const [accId, item] of accountSummaries.entries()) {
                const a = item.analysis || {};
                const c = currCode(a, item.currency);
                const pill = breakdownEl.querySelector('[data-account-id="' + accId + '"]');
                if (!pill) continue;
                pill.dataset.currency = c;
                const confirmed = Boolean(a.balance_confirmed);
                pill.classList.toggle('is-confirmed', confirmed);
                pill.classList.toggle('is-unverified', !confirmed);
                const numEl = pill.querySelector('.kpi-balance-num');
                if (numEl && Number.isFinite(a.estimated_remaining)) {
                    numEl.textContent = fmtCurr(a.estimated_remaining, c);
                }
                let tagEl = pill.querySelector('.kpi-balance-tag');
                if (!confirmed && !tagEl) {
                    tagEl = document.createElement('span');
                    tagEl.className = 'kpi-balance-tag';
                    tagEl.textContent = '未核实';
                    pill.appendChild(tagEl);
                } else if (confirmed && tagEl) {
                    tagEl.remove();
                }
            }
        }
        if (!loadedCount) {
            kpiCredit.textContent = '—';
            kpiBurn.textContent = '—';
            kpiMonthly.textContent = '等待同步（按各订阅币种分列）';
            kpiWarn.textContent = '—';
            kpiWarnSub.textContent = '同步后检查费用与闲置资源';
            return;
        }
        const creditCurrCount = Object.keys(creditByCurr).length;
        kpiCredit.textContent = confirmedCount
            ? (creditCurrCount > 1 ? '' : '合计 ') + formatGroupedTotals(creditByCurr) + '（' + confirmedCount + '/' + totalSubs + ' 已核实' + (creditCurrCount > 1 ? ' · 分币种' : '') + '）'
            : '待核实各号余额';
        const burnCurrCount = Object.keys(dailyByCurr).length;
        kpiBurn.textContent = formatGroupedTotals(dailyByCurr) + '/天';
        kpiMonthly.textContent = '月估 ' + formatGroupedTotals(monthlyByCurr) + (burnCurrCount > 1 ? '（分币种 · 含 IP 与盘）' : '（含 IP 与磁盘）');
        kpiWarn.textContent = warningSubs + ' 个订阅';
        kpiWarnSub.textContent = '已检查 ' + loadedCount + '/' + totalSubs + ' · 含余额及免费权益待核实项';
    }

    function renderAccountSummary(section, vmCount, analysis) {
        if (!analysis) return;
        const c = currCode(analysis, section.dataset.currency);
        const sym = currSym(c);
        section.dataset.currency = c;
        accountSummaries.set(section.dataset.account, { vmCount, analysis, currency: c });

        const verdictEl = section.querySelector('.account-verdict');
        if (verdictEl) {
            verdictEl.className = 'verdict-pill account-verdict verdict-' + (analysis.verdict || 'unconfigured');
            verdictEl.textContent = analysis.verdict_badge || '未设重置日';
        }

        section.querySelector('.m-burn').textContent = '月估 ' + fmtCurr(analysis.monthly_burn, c) + '（' + fmtCurr(analysis.daily_burn, c) + '/天）';
        const covered = Object.entries(analysis.hours_by_sku || {}).filter(([, h]) => h > 0)
            .map(([sku, h]) => sku.replace(/^Standard_/, '') + ' ' + +h.toFixed(1) + '/' + analysis.hours_per_sku + ' h');
        section.querySelector('.m-free-pool').textContent = analysis.incomplete ? '算力待核对' :
            (covered.length ? '预计抵扣 ' + covered.join(' · ') : '暂无预计抵扣') +
            (analysis.excess_hours > 0 ? ' (超 ' + analysis.excess_hours + ' h)' : '');
        section.querySelector('.m-disks').textContent = '免费盘 ' + analysis.free_disks_used + '/' + analysis.free_disks_limit + ' (共' + analysis.total_disks_count + ')';
        section.querySelector('.m-ips').textContent = '公网 IP ' + analysis.total_ip_count + ' 个 (' + fmtCurr(analysis.ip_monthly, c) + '/月)';

        const balancePill = section.querySelector('.fleet-balance-pill');
        if (balancePill && Number.isFinite(analysis.estimated_remaining)) {
            const confirmed = Boolean(analysis.balance_confirmed);
            balancePill.classList.toggle('is-confirmed', confirmed);
            balancePill.classList.toggle('is-unverified', !confirmed);
            balancePill.textContent = (confirmed ? '余 ' : '待核实 ') + fmtCurr(analysis.estimated_remaining, c) + (c !== 'USD' ? ' ' + c : '');
        }

        const runwayEl = section.querySelector('.m-runway');
        if (runwayEl) {
            runwayEl.textContent = (analysis.headline || '') + (analysis.verdict_text ? ' · ' + analysis.verdict_text : '');
        }

        const oldMetaBadge = section.querySelector('.fleet-account-meta .fleet-free-evidence-pill');
        if (oldMetaBadge) oldMetaBadge.remove();

        const evCard = section.querySelector('.fleet-evidence-card');
        if (evCard && analysis.free_evidence) {
            const ev = analysis.free_evidence;
            const badge = evCard.querySelector('.fleet-evidence-badge');
            const heading = evCard.querySelector('.fleet-evidence-heading');
            const explain = evCard.querySelector('.fleet-evidence-explain');
            evCard.classList.remove('is-zero', 'is-paid', 'is-recovered', 'is-pending');
            if (ev.bill_paid_detected) {
                evCard.classList.add('is-paid');
                if (badge) {
                    badge.className = 'badge rounded-pill fleet-evidence-badge text-bg-danger';
                    badge.textContent = '账单已扣计算 / 盘费';
                }
                if (explain) {
                    explain.textContent = ev.detail || '微软实际账单已出现计算或托管盘扣费，说明免费池可能超额或免费期已过；若为第二年续约学生号误扣免费项目（如双 P6 盘 / 免费机型），可尝试在 Azure 门户取消订阅后重新激活。请点右侧查看费用明细与额度规划。';
                }
            } else if (ev.bill_paid_recovered) {
                evCard.classList.add('is-recovered');
                if (heading && ev.bill_data_through) {
                    heading.textContent = '账单验证 · 截至 ' + ev.bill_data_through;
                }
                if (badge) {
                    badge.className = 'badge rounded-pill fleet-evidence-badge text-bg-warning text-dark';
                    badge.textContent = '本月曾扣费 · 已恢复免扣';
                }
                if (explain) {
                    explain.textContent = ev.bill_note || ('本月截至 ' + (ev.last_paid_date || '此前') + ' 曾产生计算或盘费，但自 ' + (ev.recovered_since || '近期') + ' 起已恢复仅计网络费（计算与托管盘为 0），本月累计将在下月 1 日重置。');
                }
            } else if (ev.bill_confirmed_zero) {
                evCard.classList.add('is-zero');
                if (heading && ev.bill_through) {
                    heading.textContent = '账单验证 · 截至 ' + ev.bill_through;
                }
                if (badge) {
                    badge.className = 'badge rounded-pill fleet-evidence-badge text-bg-success';
                    badge.textContent = analysis.free_until_effective
                        ? '账单印证免扣 · 已确认截止日'
                        : '账单印证免扣 · 待设截止日';
                }
                if (explain) {
                    explain.textContent = analysis.free_until_effective
                        ? '微软实际账单显示计算与磁盘均未扣费，且已与当前填写的免费截止日对齐，无需再额外处理。'
                        : ('微软实际账单已证明当前计算与托管盘均未扣费（' + sym + '0）；但微软未返回免费权益到期日，所以头部仍显示「待核实」。点右侧「去额度规划核认」可一键采纳到期日并解除待核实状态。');
                }
            } else {
                evCard.classList.add('is-pending');
                if (badge) {
                    badge.className = 'badge rounded-pill fleet-evidence-badge text-bg-secondary';
                    badge.textContent = '未见本期账单印证';
                }
            }
        }

        const warnBanner = section.querySelector('.m-warnings');
        if (warnBanner) {
            warnBanner.replaceChildren();
            if (analysis.warnings && analysis.warnings.length > 0) {
                warnBanner.classList.remove('d-none');
                analysis.warnings.forEach(function (w) {
                    const pill = document.createElement('span');
                    pill.className = 'badge text-bg-warning text-dark';
                    pill.textContent = w;
                    warnBanner.appendChild(pill);
                });
            } else {
                warnBanner.classList.add('d-none');
            }
        }
        updateGlobalKpis();
    }

    function injectFleetNextInputs(container) {
        container.querySelectorAll('.vm-action-group form').forEach(function (form) {
            if (!form.querySelector('input[name="next"]')) {
                const input = document.createElement('input');
                input.type = 'hidden';
                input.name = 'next';
                input.value = '/fleet';
                form.appendChild(input);
            }
        });
    }

    async function loadAccount(section, forceRefresh) {
        if (section.dataset.loading) return;
        section.dataset.loading = "true";
        const button = section.querySelector('.refresh');
        if (window.AzureSyncProgress) window.AzureSyncProgress.setBusy(button, true);
        else if (button) button.disabled = true;
        const cardProgEl = section.querySelector('.fleet-card-progress');
        const cardProg = forceRefresh && window.AzureSyncProgress
            ? window.AzureSyncProgress.start(cardProgEl, [
                { at: 0, text: '拉取当前订阅 VM 列表与开机状态…' },
                { at: 45, text: '盘点公网 IP 与 64G P6 托管磁盘…' },
                { at: 80, text: '重算 750h 免费计算池与预算续航…' }
            ], 9000)
            : null;
        const account = section.dataset.account;
        let snapshot;
        const headers = {Accept:"application/json", "X-Expected-Subscription":section.dataset.subscription};
        const vmTarget = section.querySelector('.vms');
        const invTarget = section.querySelector('.inventory');
        let vmCount = 0;
        let loaded = false;
        const verdict = section.querySelector('.account-verdict');
        verdict.textContent = forceRefresh ? '正在同步' : '读取缓存';

        try {
            const vmPath = '/account/' + account + '/vms/data' + (forceRefresh ? '?refresh=1' : '?cached=1');
            const vmRes = await fetch(vmPath + "&fleet=1", {cache:"no-store", headers});
            const vmData = await readPanelJson(vmRes);
            snapshot = vmData.snapshot;
            const info = section.querySelector('.fleet-cache-info');
            info.textContent = "";
            if (vmData.cache?.synced_at) {
                const c = vmData.cache;
                const stamp = new Date(c.synced_at * 1000).toLocaleString();
                const next = new Date(Date.now() + c.retry_after * 1000).toLocaleTimeString();
                info.textContent = document.documentElement.lang === 'en'
                    ? "VM sync " + stamp + " · TTL " + c.ttl_days + "d · " + (c.retry_after ? "Refresh after " + next : "Refresh available")
                    : "实例同步 " + stamp + " · 有效 " + c.ttl_days + " 天 · " + (c.retry_after ? next + " 后可刷新" : "可刷新");
            }
            if (!vmRes.ok) throw new Error(vmData.error || 'VM 列表加载失败');
            if (vmData.cached === false) {
                verdict.textContent = '待同步';
                vmTarget.textContent = '点击「同步实例」读取这个订阅的服务器。';
                invTarget.textContent = '尚无缓存';
                if (cardProgEl) cardProgEl.classList.add('d-none');
                return;
            }
            if (accountSummaries.delete(account)) {
                updateGlobalKpis();
                section.querySelector('.m-runway').textContent = '等待同步结果';
                section.querySelector('.m-warnings').classList.add('d-none');
                section.querySelectorAll('.fleet-metric-chip span').forEach(el => { el.textContent = '—'; });
                invTarget.textContent = '附属资源待同步';
            }
            vmCount = vmData.count || 0;
            if (!vmCount) {
                vmTarget.innerHTML = '<div class="py-2 small text-body-secondary">当前订阅暂无 VPS。</div>';
            } else {
                vmTarget.innerHTML =
                    '<div class="table-panel vm-table-scroll"><table class="table table-hover align-middle mb-0 vm-table">' +
                    '<thead><tr><th>名称</th><th>IP 地址</th><th>位置</th><th>规格</th><th>状态</th><th class="text-end">操作</th></tr></thead>' +
                    '<tbody>' + vmData.html + '</tbody></table></div>';
                injectFleetNextInputs(vmTarget);
                window.FleetTools.rows(section);
            }
            loaded = true;
        } catch (err) {
            verdict.textContent = '同步未完成';
            if (accountSummaries.has(account)) {
                verdict.textContent = '同步失败，显示上次快照';
                section.querySelector('.m-runway').textContent = err.message || 'VM 查询失败';
            } else vmTarget.textContent = err.message || 'VM 查询失败';
            if (cardProg) cardProg.fail(err.message || 'VM 查询失败');
            return;
        } finally {
            if (!loaded) {
                delete section.dataset.loading;
            filterCards();
                if (window.AzureSyncProgress) window.AzureSyncProgress.setBusy(button, false);
                else if (button) button.disabled = false;
            }
        }

        try {
            const invPath = '/account/' + account + '/inventory' + (forceRefresh ? '?refresh=1' : '?cached=1');
            const invRes = snapshot ? null : await fetch(invPath, {cache:'no-store', headers});
            const invData = snapshot || await readPanelJson(invRes);
            if (invData.error || (invRes && !invRes.ok)) throw new Error(invData.error || '附属资源加载失败');
            if (invData.cached === false) {
                verdict.textContent = '实例缓存';
                invTarget.textContent = '同步实例后可查看附属资源。';
                if (cardProgEl) cardProgEl.classList.add('d-none');
                return;
            }
            invTarget.innerHTML = invData.html;
            const invDetails = section.querySelector('.fleet-inventory-details');
            const orphanBadge = section.querySelector('.m-orphan-badge');
            const hasOrphan = Number(invData.orphan_rgs || 0) > 0
                || Number(invData.analysis?.unattached_ip_count || 0) > 0
                || Number(invData.analysis?.unattached_disk_count || 0) > 0;
            if (orphanBadge) orphanBadge.classList.toggle('d-none', !hasOrphan);
            if (invDetails && (hasOrphan || invData.cleanup_impact)) invDetails.open = true;
            if (invData.analysis) {
                renderAccountSummary(section, vmCount, invData.analysis);
            }
            if (cardProg) cardProg.finish('订阅实例与附属资源已同步', 1400);
            return true;
        } catch (err) {
            verdict.textContent = '附属资源未同步';
            if (cardProg) cardProg.fail(err.message || '附属资源查询失败');
            invTarget.innerHTML =
                '<div class="text-danger small py-2 d-flex align-items-center gap-2">' +
                '<span class="inventory-error"></span>' +
                '<button class="btn btn-sm btn-outline-secondary py-0 px-2 retry-inv" type="button">重试</button>' +
                '</div>';
            invTarget.querySelector('.inventory-error').textContent = err.message || '附属资源查询失败';
            const retryBtn = invTarget.querySelector('.retry-inv');
            if (retryBtn) {
                retryBtn.addEventListener('click', function () { loadAccount(section, true); });
            }
        } finally {
            delete section.dataset.loading;
            filterCards();
            if (window.AzureSyncProgress) window.AzureSyncProgress.setBusy(button, false);
            else if (button) button.disabled = false;
        }
    }

    const cards = [...document.querySelectorAll('.fleet-account-card')];
    window.FleetTools.setup(cards);
    cards.forEach(function (card) {
        const btn = card.querySelector('.refresh');
        if (btn) btn.addEventListener('click', function () { loadAccount(card, true); });
    });

    const refreshAllBtn = document.getElementById('fleet-refresh-all');
    const batchProgressEl = document.getElementById('fleet-batch-progress');
    if (refreshAllBtn) {
        refreshAllBtn.addEventListener('click', function () {
            const queue = cards.filter(card => !card.classList.contains("d-none") && !card.querySelector(".fleet-account-body").hidden);
            if (!queue.length) return;
            if (window.AzureSyncProgress) window.AzureSyncProgress.setBusy(refreshAllBtn, true);
            else refreshAllBtn.disabled = true;
            const total = queue.length;
            const batchProg = window.AzureSyncProgress
                ? window.AzureSyncProgress.start(batchProgressEl, [{ at: 0, text: '准备依次同步 ' + total + ' 个订阅…' }], 1000, true)
                : null;
            async function w() {
                let failed = 0;
                for (let idx = 0; idx < queue.length; idx++) {
                    const card = queue[idx];
                    const name = card.querySelector('h2')?.textContent || ('订阅 #' + (idx + 1));
                    if (batchProg) batchProg.step(((idx + 0.25) / total) * 100, '正在同步 (' + (idx + 1) + '/' + total + ')：' + name);
                    if (!await loadAccount(card, true)) failed++;
                    if (batchProg) batchProg.step(((idx + 1) / total) * 100, '已完成 (' + (idx + 1) + '/' + total + ')：' + name);
                }
                if (failed) batchProg?.fail(failed + ' / ' + total + ' 个订阅未同步，请查看各订阅提示');
                else batchProg?.finish('全部 ' + total + ' 个可见订阅已同步完成', 2200);
            }
            w().catch(err => {
                if (batchProg) batchProg.fail(err.message || '批量同步失败');
            }).finally(() => {
                if (window.AzureSyncProgress) window.AzureSyncProgress.setBusy(refreshAllBtn, false);
                else refreshAllBtn.disabled = false;
            });
        });
    }

    const searchInput = document.getElementById('fleet-search');
    function filterCards() {
        const q = searchInput?.value.trim().toLowerCase();
        cards.forEach(card => card.classList.toggle('d-none', Boolean(q && !card.textContent.toLowerCase().includes(q))));
    }
    searchInput?.addEventListener('input', filterCards);

    async function worker() {
        let index = 0;
        async function read() {
            while (index < cards.length) await loadAccount(cards[index++], false);
        }
        await Promise.all([read(), read()]);
    }
    worker().then(updateGlobalKpis);

    // Poll the local task log only. Coalesce simultaneous completions per subscription.
    const pending = new Set(document.querySelectorAll('[data-active-op]'));
    const dirty = new Set();
    async function pollTasks() {
        if (!document.hidden) {
            for (const row of pending) {
                try {
                    const res = await fetch(row.dataset.activeOp, {cache: 'no-store'});
                    if (res.redirected || [401,403].includes(res.status)) return;
                    if (!res.ok) throw new Error();
                    const data = await readPanelJson(res);
                    row.dataset.failures = '0';
                    row.querySelector('.op-status-text').textContent = data.status;
                    if (row.previousElementSibling?.id === 'fleet-recent-summary') {
                        row.previousElementSibling.textContent = '最近任务 · ' + row.dataset.action + ' · ' + data.status;
                    }
                    if (data.finished) {
                        if (data.ip_detail && !row.querySelector(".ip-result")) window.FleetTools.ip(row, data.ip_detail);
                        pending.delete(row);
                        if (data.status === '成功') dirty.add(row.dataset.opCred);
                    }
                } catch {
                    row.dataset.failures = String(Number(row.dataset.failures || 0) + 1);
                    if (Number(row.dataset.failures) >= 4) {
                        row.querySelector('.op-status-text').textContent = '同步未完成';
                        pending.delete(row);
                    }
                }
            }
            for (const id of dirty) {
                if ([...pending].some(row => row.dataset.opCred === id)) continue;
                const card = cards.find(item => item.dataset.account === id);
                if (card?.dataset.loading) continue;
                dirty.delete(id);
                if (card) await loadAccount(card, true);
            }
        }
        if (pending.size || dirty.size) setTimeout(pollTasks, document.hidden ? 15000 : 5000);
    }
    if (pending.size) setTimeout(pollTasks, 5000);
})();
