(() => {
    const toggle = document.querySelector(".http-warning-toggle");
    if (!toggle) return;
    const advice = document.getElementById("http-advice");
    const slot = advice.parentElement;
    let pinned = false;
    function update() {
        if (pinned && window.scrollY <= 0) {
            pinned = false;
            slot.style.height = "";
            advice.classList.remove("is-floating");
        }
        const visible = pinned || slot.getBoundingClientRect().bottom > toggle.getBoundingClientRect().bottom;
        toggle.setAttribute("aria-expanded", String(visible));
        advice.setAttribute("aria-hidden", String(!visible));
    }
    function close() {
        pinned = false;
        slot.style.height = "";
        slot.hidden = true;
        advice.classList.remove("is-floating");
        update();
    }
    toggle.addEventListener("click", () => {
        if (toggle.getAttribute("aria-expanded") === "true") {
            if (pinned) {
                advice.classList.remove("is-floating");
                slot.style.height = "";
                pinned = false;
                update();
            } else close();
        } else {
            pinned = window.scrollY > 0;
            if (pinned) slot.style.height = slot.offsetHeight + "px";
            slot.hidden = false;
            advice.classList.toggle("is-floating", pinned);
            update();
        }
    });
    document.addEventListener("keydown", e => {
        if (e.key === "Escape" && pinned) toggle.click();
    });
    window.addEventListener("scroll", update, {passive:true});
    new ResizeObserver(update).observe(slot);
    update();
})();

async function readPanelJson(response) {
    if (response.redirected || response.status === 401) {
        throw new Error("登录状态已失效，请刷新页面重新登录。");
    }
    if (!(response.headers.get("content-type") || "").toLowerCase().includes("application/json")) {
        throw new Error("服务未返回有效数据（HTTP " + response.status + "），请检查面板服务或反向代理。");
    }
    try {
        return await response.json();
    } catch {
        throw new Error("服务返回的数据不完整，请稍后重试。");
    }
}

window.AzureSyncProgress = {
    setBusy: function (btn, busy) {
        if (!btn) return;
        btn.disabled = Boolean(busy);
        btn.classList.toggle("is-busy", Boolean(busy));
    },
    start: function (container, stages, estMs, manualMode) {
        if (!container) {
            return { step: function () {}, finish: function () {}, fail: function () {} };
        }
        if (container._syncCooldownTimer) {
            window.clearInterval(container._syncCooldownTimer);
            container._syncCooldownTimer = null;
        }
        container.classList.remove("d-none");
        container.replaceChildren();

        var card = document.createElement("div");
        card.className = "sync-progress-card";
        var head = document.createElement("div");
        head.className = "sync-progress-head";
        var label = document.createElement("span");
        label.className = "sync-progress-label";
        var spin = document.createElement("span");
        spin.className = "spinner-border spinner-border-sm text-primary";
        spin.setAttribute("aria-hidden", "true");
        var labelText = document.createElement("span");
        labelText.textContent = (stages && stages[0] && stages[0].text) || "正在同步…";
        label.append(spin, labelText);

        var meta = document.createElement("span");
        meta.className = "sync-progress-meta";
        meta.textContent = "6% · 0.0s";
        head.append(label, meta);

        var track = document.createElement("div");
        track.className = "sync-progress-track";
        var fill = document.createElement("div");
        fill.className = "sync-progress-fill";
        fill.style.width = "6%";
        track.appendChild(fill);
        card.append(head, track);
        container.appendChild(card);

        var startTs = performance.now();
        var stopped = false;
        var timerId = manualMode ? null : window.setInterval(function () {
            if (stopped) return;
            var elapsed = performance.now() - startTs;
            var ratio = Math.min(1, elapsed / Math.max(2000, estMs || 9000));
            var pct = Math.min(92, Math.round(6 + 86 * (1 - Math.pow(1 - ratio, 2.2))));
            fill.style.width = pct + "%";
            meta.textContent = pct + "% · " + (elapsed / 1000).toFixed(1) + "s";
            if (stages && stages.length) {
                for (var i = stages.length - 1; i >= 0; i--) {
                    if (pct >= stages[i].at) {
                        labelText.textContent = stages[i].text;
                        break;
                    }
                }
            }
        }, 180);

        return {
            step: function (pct, text) {
                if (stopped) return;
                var clamped = Math.max(4, Math.min(99, Math.round(pct)));
                fill.style.width = clamped + "%";
                if (text) labelText.textContent = text;
                var elapsed = ((performance.now() - startTs) / 1000).toFixed(1);
                meta.textContent = clamped + "% · " + elapsed + "s";
            },
            finish: function (doneText, autoHideMs) {
                if (stopped) return;
                stopped = true;
                if (timerId) window.clearInterval(timerId);
                var secs = ((performance.now() - startTs) / 1000).toFixed(1);
                fill.style.width = "100%";
                fill.classList.add("is-done");
                spin.className = "bi bi-check-circle-fill text-success";
                labelText.textContent = doneText || "同步完成";
                meta.textContent = "100% · " + secs + "s";
                if (autoHideMs > 0) {
                    window.setTimeout(function () {
                        if (container.contains(card)) container.classList.add("d-none");
                    }, autoHideMs);
                }
            },
            fail: function (errText) {
                if (stopped) return;
                stopped = true;
                if (timerId) window.clearInterval(timerId);
                var msg = String(errText || "同步失败");
                var coolMatch = msg.match(/(\d+)\s*秒/);
                if (coolMatch && /等待|冷却|限流|再试|后再同步/.test(msg)) {
                    var totalWait = Math.max(1, Number(coolMatch[1]));
                    var remaining = totalWait;
                    card.classList.add("is-cooldown");
                    fill.classList.add("is-cooldown");
                    spin.className = "bi bi-hourglass-split text-warning-emphasis";
                    var renderCool = function () {
                        var pct = Math.max(4, Math.min(100, Math.round((remaining / totalWait) * 100)));
                        fill.style.width = pct + "%";
                        labelText.textContent = "接口防高频冷却中，还需等待 " + remaining + " 秒后可重新同步";
                        meta.textContent = "冷却 · " + remaining + "s";
                    };
                    renderCool();
                    container._syncCooldownTimer = window.setInterval(function () {
                        remaining -= 1;
                        if (remaining <= 0) {
                            window.clearInterval(container._syncCooldownTimer);
                            container._syncCooldownTimer = null;
                            card.classList.remove("is-cooldown");
                            fill.classList.remove("is-cooldown");
                            fill.classList.add("is-done");
                            fill.style.width = "100%";
                            spin.className = "bi bi-check-circle-fill text-success";
                            labelText.textContent = "冷却结束，现在可以重新同步了";
                            meta.textContent = "就绪";
                            window.setTimeout(function () {
                                if (container.contains(card)) container.classList.add("d-none");
                            }, 2500);
                            return;
                        }
                        renderCool();
                    }, 1000);
                    return;
                }
                var secs = ((performance.now() - startTs) / 1000).toFixed(1);
                card.classList.add("is-error-state");
                fill.classList.add("is-error");
                fill.style.width = "100%";
                spin.className = "bi bi-exclamation-triangle-fill text-danger";
                labelText.textContent = msg;
                meta.textContent = "失败 · " + secs + "s";
            }
        };
    }
};

document.addEventListener("DOMContentLoaded", function () {
    "use strict";

    function showAppToast(message, isWarning) {
        var container = document.querySelector(".app-toast-container");
        if (!container) {
            container = document.createElement("div");
            container.className = "toast-container position-fixed app-toast-container";
            document.body.appendChild(container);
        }

        var element = document.createElement("div");
        element.className = "toast app-toast" + (isWarning ? " app-toast-warning" : "");
        element.setAttribute("role", "status");
        element.setAttribute("aria-live", "polite");
        element.setAttribute("aria-atomic", "true");
        element.dataset.bsDelay = "4000";
        element.innerHTML = [
            '<div class="d-flex align-items-center gap-3">',
            '<span class="app-toast-icon" aria-hidden="true"><i class="bi"></i></span>',
            '<div class="toast-body flex-grow-1 p-0"></div>',
            '<button type="button" class="btn-close app-toast-close" data-bs-dismiss="toast" aria-label="关闭"></button>',
            "</div>"
        ].join("");
        element.querySelector(".bi").classList.add(isWarning ? "bi-exclamation-lg" : "bi-check-lg");
        element.querySelector(".toast-body").textContent = message;
        element.addEventListener("hidden.bs.toast", function () {
            element.remove();
        });
        container.appendChild(element);
        bootstrap.Toast.getOrCreateInstance(element).show();
    }

    document.querySelectorAll(".app-toast").forEach(function (element) {
        bootstrap.Toast.getOrCreateInstance(element).show();
    });

    document.querySelectorAll("[data-submit-on-change]").forEach(function (element) {
        element.addEventListener("change", function () {
            if (element.form) {
                element.form.requestSubmit();
            }
        });
    });

    document.querySelectorAll("[data-page-jump]").forEach(function (element) {
        element.addEventListener("keydown", function (event) {
            if (event.key === "Enter" && element.form) {
                event.preventDefault();
                element.form.requestSubmit();
            }
        });
    });

    document.querySelectorAll("[data-settings-tab]").forEach(function (element) {
        element.addEventListener("shown.bs.tab", function () {
            var url = new URL(window.location.href);
            url.searchParams.set("tab", element.dataset.settingsTab);
            window.history.replaceState({}, "", url.toString());
        });
    });

    var vmTableBody = document.getElementById("vm-table-body");
    if (vmTableBody) {
        var vmCount = document.getElementById("vm-count");
        var vmRefresh = document.getElementById("vm-refresh");
        var vmSyncProgEl = document.getElementById("vm-sync-progress");

        function setVmLoading(forceRefresh) {
            vmTableBody.setAttribute("aria-busy", "true");
            vmCount.textContent = "加载中";
            window.AzureSyncProgress.setBusy(vmRefresh, true);
            vmTableBody.innerHTML = [
                '<tr><td colspan="6" class="empty-state">',
                '<span class="spinner-border spinner-border-sm me-2" aria-hidden="true"></span>',
                "正在加载 VM...",
                "</td></tr>"
            ].join("");
            if (forceRefresh && vmSyncProgEl) {
                return window.AzureSyncProgress.start(vmSyncProgEl, [
                    { at: 0, text: "连接 Azure 拉取订阅下虚拟机列表…" },
                    { at: 45, text: "同步公网 IPv4 / IPv6 与电源运行状态…" },
                    { at: 80, text: "写入本地缓存并渲染实例操作面板…" }
                ], 7000);
            }
            return null;
        }

        function setVmError(message) {
            vmTableBody.setAttribute("aria-busy", "false");
            vmCount.textContent = "加载失败";
            vmTableBody.innerHTML = [
                '<tr><td colspan="6" class="empty-state">',
                '<div class="text-danger mb-3"></div>',
                '<button class="btn btn-sm btn-warning" type="button" data-vm-retry>',
                '<i class="bi bi-arrow-clockwise" aria-hidden="true"></i> 重试',
                "</button></td></tr>"
            ].join("");
            vmTableBody.querySelector(".text-danger").textContent = message;
        }

        function loadVms(forceRefresh) {
            var vmProg = setVmLoading(forceRefresh);
            var vmListUrl = new URL(vmTableBody.dataset.vmListUrl, window.location.origin);
            if (forceRefresh) {
                vmListUrl.searchParams.set("refresh", "1");
            } else {
                vmListUrl.searchParams.set("cached", "1");
            }
            return fetch(vmListUrl.toString(), {
                cache: "no-store",
                headers: {"Accept": "application/json"}
            }).then(function (response) {
                if (response.redirected) {
                    window.location.assign(response.url);
                    return null;
                }
                return readPanelJson(response).then(function (payload) {
                    if (!response.ok) {
                        throw new Error(payload.error || "VM 列表加载失败，请稍后重试");
                    }
                    return payload;
                });
            }).then(function (payload) {
                if (!payload) {
                    return;
                }
                if (payload.cached === false) {
                    vmCount.textContent = "待同步";
                    vmTableBody.setAttribute("aria-busy", "false");
                    vmTableBody.innerHTML = '<tr><td colspan="6" class="text-center py-4">暂无有效快照，请点击「同步刷新实例」读取 Azure 实例。</td></tr>';
                    if (vmSyncProgEl) vmSyncProgEl.classList.add("d-none");
                    return;
                }
                vmTableBody.innerHTML = payload.html;
                vmTableBody.setAttribute("aria-busy", "false");
                vmCount.textContent = payload.count + " 台";
                if (vmProg) vmProg.finish("已刷新 " + payload.count + " 台实例", 1400);
                return payload;
            }).catch(function (error) {
                if (vmProg) vmProg.fail(error.message || "VM 列表加载失败");
                setVmError(error.message || "VM 列表加载失败，请稍后重试");
                return null;
            }).finally(function () {
                window.AzureSyncProgress.setBusy(vmRefresh, false);
            });
        }

        function clearVmOperationFromUrl() {
            var currentUrl = new URL(window.location.href);
            currentUrl.searchParams.delete("operation_id");
            window.history.replaceState({}, "", currentUrl.toString());
        }

        var statusFailures = 0;
        function waitForVmOperation() {
            if (document.hidden) {
                window.setTimeout(waitForVmOperation, 15000);
                return;
            }
            var operationUrl = vmTableBody.dataset.vmOperationUrl;
            if (!operationUrl) {
                return;
            }
            fetch(operationUrl, {
                cache: "no-store",
                headers: {"Accept": "application/json"}
            }).then(function (response) {
                if (response.redirected) {
                    window.location.assign(response.url);
                    return null;
                }
                if (response.status === 404) {
                    clearVmOperationFromUrl();
                    return null;
                }
                if (!response.ok) {
                    throw new Error("任务状态读取失败");
                }
                return readPanelJson(response);
            }).then(function (payload) {
                if (!payload) {
                    return;
                }
                statusFailures = 0;
                if (!payload.finished) {
                    window.setTimeout(waitForVmOperation, 8000);
                    return;
                }
                clearVmOperationFromUrl();
                if (payload.status === "成功") {
                    loadVms(true).then(function (listPayload) {
                        if (!listPayload) {
                            return null;
                        }
                        showAppToast("任务完成，VM 列表已刷新");
                    });
                } else showAppToast("任务未完成，请查看任务日志");
            }).catch(function () {
                if (++statusFailures < 4) window.setTimeout(waitForVmOperation, 15000);
                else showAppToast("任务状态读取失败");
            });
        }

        vmRefresh.addEventListener("click", function () {
            loadVms(true);
        });
        vmTableBody.addEventListener("click", function (event) {
            if (event.target.closest("[data-vm-retry]")) {
                loadVms(true);
            }
        });
        loadVms(false).finally(waitForVmOperation);
    }

    var costContent = document.getElementById("cost-overview-content");
    if (costContent) {
        var costRefresh = document.getElementById("cost-refresh");
        var costRefreshAll = document.getElementById("cost-refresh-all");
        var costAccountSelect = document.getElementById("cost-account");
        var costBatchProgress = document.getElementById("cost-batch-progress");
        var costBatchRunning = false;
        var costChartElement = null;
        var costChartFrame = null;
        var svgNamespace = "http://www.w3.org/2000/svg";

        function createSvgElement(tagName, attributes, text) {
            var element = document.createElementNS(svgNamespace, tagName);
            Object.keys(attributes || {}).forEach(function (name) {
                element.setAttribute(name, attributes[name]);
            });
            if (text !== undefined) {
                element.textContent = text;
            }
            return element;
        }

        function renderCostLineChart(chart) {
            var points;
            try {
                points = JSON.parse(chart.dataset.chartPoints || "[]");
            } catch (error) {
                points = [];
            }
            if (!points.length) {
                chart.replaceChildren();
                return;
            }

            var chartContainer = chart.closest(".cost-line-chart-wrap");
            var chartWidth = Math.max(chartContainer.clientWidth, 280);
            var chartHeight = 220;
            var plotLeft = 54;
            var plotRight = 20;
            var plotTop = 16;
            var plotBottom = 174;
            var labelY = 207;
            var plotWidth = chartWidth - plotLeft - plotRight;
            var pointSpacing = plotWidth / Math.max(1, points.length - 1);
            var maxDateLabels = Math.max(2, Math.floor(plotWidth / 48) + 1);
            var visibleDateLabels = Math.min(points.length, maxDateLabels);
            var dateLabelIndexes = new Set();
            if (visibleDateLabels === 1) {
                dateLabelIndexes.add(0);
            } else {
                for (var labelIndex = 0; labelIndex < visibleDateLabels; labelIndex += 1) {
                    dateLabelIndexes.add(Math.round(
                        labelIndex * (points.length - 1) / (visibleDateLabels - 1)
                    ));
                }
            }
            var minCost = Number(chart.dataset.chartMin || 0);
            var maxCost = Number(chart.dataset.chartMax || 0);
            var zeroRatio = Number(chart.dataset.chartZeroRatio || 0.5);
            var currency = chart.dataset.chartCurrency || "";

            function pointX(index) {
                return points.length === 1
                    ? chartWidth / 2
                    : plotLeft + pointSpacing * index;
            }

            function pointY(ratio) {
                var normalized = Math.min(1, Math.max(0, Number(ratio)));
                return plotTop + normalized * (plotBottom - plotTop);
            }

            chart.style.width = Math.ceil(chartWidth) + "px";
            chart.setAttribute("viewBox", "0 0 " + chartWidth + " " + chartHeight);
            chart.replaceChildren();

            [plotTop, plotBottom].forEach(function (y) {
                chart.appendChild(createSvgElement("line", {
                    "class": "cost-chart-grid-line",
                    "x1": plotLeft,
                    "x2": chartWidth - plotRight,
                    "y1": y,
                    "y2": y
                }));
            });

            var zeroY = pointY(zeroRatio);
            chart.appendChild(createSvgElement("line", {
                "class": "cost-chart-grid-line cost-chart-zero-line",
                "x1": plotLeft,
                "x2": chartWidth - plotRight,
                "y1": zeroY,
                "y2": zeroY
            }));

            if (maxCost === minCost) {
                chart.appendChild(createSvgElement("text", {
                    "class": "cost-chart-axis-label",
                    "x": 4,
                    "y": zeroY + 4
                }, maxCost.toFixed(2)));
            } else {
                chart.appendChild(createSvgElement("text", {
                    "class": "cost-chart-axis-label",
                    "x": 4,
                    "y": plotTop + 4
                }, maxCost.toFixed(2)));
                chart.appendChild(createSvgElement("text", {
                    "class": "cost-chart-axis-label",
                    "x": 4,
                    "y": plotBottom + 4
                }, minCost.toFixed(2)));
            }

            var coordinates = points.map(function (point, index) {
                return pointX(index) + "," + pointY(point.chart_ratio);
            });
            chart.appendChild(createSvgElement("polyline", {
                "class": "cost-chart-line",
                "points": coordinates.join(" ")
            }));

            points.forEach(function (point, index) {
                var x = pointX(index);
                var y = pointY(point.chart_ratio);
                var amount = Number(point.cost || 0).toFixed(2);
                var pointLabel = point.date + "：" + amount + " " + currency;
                var circle = createSvgElement("circle", {
                    "class": "cost-chart-point",
                    "cx": x,
                    "cy": y,
                    "r": 4,
                    "tabindex": 0,
                    "aria-label": pointLabel
                });
                circle.appendChild(createSvgElement("title", {}, pointLabel));
                chart.appendChild(circle);
                if (dateLabelIndexes.has(index)) {
                    chart.appendChild(createSvgElement("text", {
                        "class": "cost-chart-date-label",
                        "x": x,
                        "y": labelY
                    }, point.date.slice(5)));
                }
            });
        }

        function initializeCostChart() {
            costChartElement = costContent.querySelector("[data-cost-line-chart]");
            if (costChartElement) {
                renderCostLineChart(costChartElement);
            }
        }

        function setCostLoading(forceRefresh) {
            costChartElement = null;
            costContent.setAttribute("aria-busy", "true");
            window.AzureSyncProgress.setBusy(costRefresh, true);
            if (forceRefresh) {
                costContent.replaceChildren();
                var holder = document.createElement("div");
                holder.className = "my-3";
                costContent.appendChild(holder);
                return window.AzureSyncProgress.start(holder, [
                    { at: 0, text: "连接微软 Cost Management 接口…" },
                    { at: 35, text: "拉取本月每日消费趋势与资源明细…" },
                    { at: 75, text: "反检计算与托管盘是否 $0 免扣…" }
                ], 8000);
            }
            costContent.innerHTML = [
                '<div class="cost-loading-state">',
                '<span class="spinner-border spinner-border-sm" aria-hidden="true"></span>',
                "正在加载费用数据...",
                "</div>"
            ].join("");
            return null;
        }

        function setCostError(message, retryAfter) {
            costChartElement = null;
            costContent.setAttribute("aria-busy", "false");
            costContent.innerHTML = [
                '<div class="cost-error-state">',
                '<i class="bi bi-exclamation-circle" aria-hidden="true"></i>',
                '<div class="text-danger"></div>',
                '<button class="btn btn-sm btn-warning" type="button" data-cost-retry>',
                '<i class="bi bi-arrow-clockwise" aria-hidden="true"></i> 重试',
                "</button></div>"
            ].join("");
            var errorMessage = costContent.querySelector(".text-danger");
            errorMessage.textContent = message;
            if (retryAfter > 0) {
                var retryButton = costContent.querySelector("[data-cost-retry]");
                var retryDeadline = Date.now() + retryAfter * 1000;
                retryButton.disabled = true;
                costRefresh.disabled = true;
                if (costRefreshAll) costRefreshAll.disabled = true;

                function updateRetryButton() {
                    var seconds = Math.max(
                        0,
                        Math.ceil((retryDeadline - Date.now()) / 1000)
                    );
                    if (seconds <= 0) {
                        errorMessage.textContent = "Azure 费用接口限流已解除，可以重新尝试";
                        retryButton.textContent = "重试";
                        retryButton.disabled = false;
                        costRefresh.disabled = false;
                        if (costRefreshAll) costRefreshAll.disabled = false;
                        return;
                    }
                    errorMessage.textContent = (
                        "Azure 费用接口正在限流，请在 " + seconds + " 秒后重试"
                    );
                    retryButton.textContent = seconds + " 秒后可重试";
                    window.setTimeout(updateRetryButton, 1000);
                }

                updateRetryButton();
            }
        }

        function loadCosts(forceRefresh) {
            var costProg = setCostLoading(forceRefresh);
            var rateLimited = false;
            var url = new URL(costContent.dataset.costUrl, window.location.href);
            if (!forceRefresh) url.searchParams.set("cached", "1");
            if (forceRefresh) {
                url.searchParams.set("refresh", "1");
            }
            fetch(url.toString(), {
                headers: {"Accept": "application/json"}
            }).then(function (response) {
                if (response.redirected) {
                    window.location.assign(response.url);
                    return null;
                }
                return readPanelJson(response).then(function (payload) {
                    if (!response.ok) {
                        var requestError = new Error(payload.error || "费用数据加载失败，请稍后重试");
                        requestError.retryAfter = Number(payload.retry_after || 0);
                        throw requestError;
                    }
                    return payload;
                });
            }).then(function (payload) {
                if (!payload) {
                    return;
                }
                if (costProg) costProg.finish("实际账单同步完成", 0);
                costContent.innerHTML = payload.html;
                costContent.setAttribute("aria-busy", "false");
                initializeCostChart();
            }).catch(function (error) {
                if (costProg) costProg.fail(error.message || "拉取失败");
                rateLimited = error.retryAfter > 0;
                setCostError(
                    error.message || "费用数据加载失败，请稍后重试",
                    error.retryAfter || 0
                );
            }).finally(function () {
                window.AzureSyncProgress.setBusy(costRefresh, rateLimited);
                if (!rateLimited) {
                    costRefresh.disabled = false;
                }
            });
        }

        costRefresh.addEventListener("click", function () {
            if (!costBatchRunning) {
                loadCosts(true);
            }
        });
        if (costRefreshAll && costBatchProgress) {
            function renderBatchBanner(tone, headline, detail, pct) {
                costBatchProgress.classList.remove("d-none", "is-ok", "is-warn");
                if (tone) {
                    costBatchProgress.classList.add(tone);
                }
                costBatchProgress.replaceChildren();
                var top = document.createElement("div");
                top.className = "d-flex flex-wrap align-items-center justify-content-between gap-2";
                var title = document.createElement("strong");
                title.textContent = headline;
                top.appendChild(title);
                if (detail) {
                    var sub = document.createElement("span");
                    sub.className = "small text-body-secondary";
                    sub.textContent = detail;
                    top.appendChild(sub);
                }
                costBatchProgress.appendChild(top);
                if (typeof pct === "number") {
                    var track = document.createElement("div");
                    track.className = "cost-batch-track";
                    var fill = document.createElement("div");
                    fill.className = "cost-batch-fill";
                    fill.style.width = Math.max(0, Math.min(100, pct)) + "%";
                    track.appendChild(fill);
                    costBatchProgress.appendChild(track);
                }
            }

            costRefreshAll.addEventListener("click", async function () {
                if (costBatchRunning) {
                    return;
                }
                var dataEl = document.getElementById("cost-accounts-data");
                var accounts = [];
                try {
                    accounts = JSON.parse(dataEl ? dataEl.textContent : "[]");
                } catch (error) {
                    accounts = [];
                }
                if (!accounts.length) {
                    return;
                }
                var currentId = Number(costRefreshAll.dataset.currentId || 0);
                accounts.sort(function (a, b) {
                    return (a.id === currentId ? -1 : 0) - (b.id === currentId ? -1 : 0);
                });

                costBatchRunning = true;
                costRefresh.disabled = true;
                costRefreshAll.disabled = true;
                if (costAccountSelect) {
                    costAccountSelect.disabled = true;
                }
                window.AzureSyncProgress.setBusy(costRefreshAll, true);

                var okCount = 0;
                var failedLabels = [];
                var pausedAfter = 0;
                var pausedAtLabel = "";

                try {
                    for (var idx = 0; idx < accounts.length; idx += 1) {
                        var acc = accounts[idx];
                        renderBatchBanner(
                            "",
                            "正在刷新账单（" + (idx + 1) + "/" + accounts.length + "）",
                            acc.label,
                            Math.round((idx / accounts.length) * 100)
                        );
                        var reqUrl = new URL(acc.url, window.location.href);
                        reqUrl.searchParams.set("refresh", "1");
                        try {
                            var resp = await fetch(reqUrl.toString(), {
                                headers: {"Accept": "application/json"}
                            });
                            if (resp.redirected) {
                                window.location.assign(resp.url);
                                return;
                            }
                            var payload = await readPanelJson(resp);
                            if (resp.status === 429) {
                                pausedAfter = Math.max(1, Number(payload.retry_after || 60));
                                pausedAtLabel = acc.label;
                                break;
                            }
                            if (!resp.ok) {
                                failedLabels.push(acc.label);
                            } else {
                                okCount += 1;
                                if (acc.id === currentId) {
                                    costContent.innerHTML = payload.html;
                                    costContent.setAttribute("aria-busy", "false");
                                    initializeCostChart();
                                }
                            }
                        } catch (err) {
                            failedLabels.push(acc.label);
                        }
                        if (idx + 1 < accounts.length) {
                            await new Promise(function (resolve) { window.setTimeout(resolve, 600); });
                        }
                    }

                    if (pausedAfter > 0) {
                        var deadline = Date.now() + pausedAfter * 1000;
                        function tickCooldown() {
                            var left = Math.max(0, Math.ceil((deadline - Date.now()) / 1000));
                            if (left <= 0) {
                                costRefresh.disabled = false;
                                costRefreshAll.disabled = false;
                                renderBatchBanner(
                                    "is-warn",
                                    "限流已解除（已完成 " + okCount + "/" + accounts.length + " 个）",
                                    "可再次点击「刷新全部」继续。",
                                    Math.round((okCount / accounts.length) * 100)
                                );
                                return;
                            }
                            renderBatchBanner(
                                "is-warn",
                                "遇到 Azure 限流已暂停（已完成 " + okCount + "/" + accounts.length + " 个）",
                                pausedAtLabel + " · 请 " + left + " 秒后重试",
                                Math.round((okCount / accounts.length) * 100)
                            );
                            window.setTimeout(tickCooldown, 1000);
                        }
                        tickCooldown();
                    } else if (failedLabels.length) {
                        renderBatchBanner(
                            "is-warn",
                            "已刷新 " + okCount + "/" + accounts.length + " 个订阅（" + failedLabels.length + " 个失败）",
                            "失败：" + failedLabels.join("、"),
                            100
                        );
                    } else {
                        renderBatchBanner(
                            "is-ok",
                            "全部 " + okCount + " 个订阅账单已刷新完成",
                            "切换上方订阅即可直接查看最新结果。",
                            100
                        );
                        showAppToast("全部 " + okCount + " 个订阅账单已刷新");
                    }
                } finally {
                    costBatchRunning = false;
                    window.AzureSyncProgress.setBusy(costRefreshAll, false);
                    if (costAccountSelect) {
                        costAccountSelect.disabled = false;
                    }
                    if (!pausedAfter) {
                        costRefresh.disabled = false;
                        costRefreshAll.disabled = false;
                    }
                }
            });
        }
        costContent.addEventListener("click", function (event) {
            if (!costBatchRunning && event.target.closest("[data-cost-retry]")) {
                loadCosts(true);
            }
        });
        window.addEventListener("resize", function () {
            if (!costChartElement || !costChartElement.isConnected) {
                return;
            }
            if (costChartFrame) {
                window.cancelAnimationFrame(costChartFrame);
            }
            costChartFrame = window.requestAnimationFrame(function () {
                renderCostLineChart(costChartElement);
                costChartFrame = null;
            });
        });
        loadCosts(false);
    }

    var accountModal = document.getElementById("account-modal");
    if (accountModal) {
        var accountForm = document.getElementById("account-form");
        var accountTitle = document.getElementById("account-modal-title");
        var accountSecret = accountForm.querySelector('[name="client_secret"]');
        var accountSecretHint = document.getElementById("account-secret-hint");
        var accountErrors = document.getElementById("account-modal-errors");

        function setAccountMode(editMode, device) {
            for (const key of ["client_id", "tenant_id", "subscription_id"]) {
                accountForm.elements[key].readOnly = device;
            }
            accountSecret.value = "";
            accountSecret.disabled = device;
            accountSecret.required = !editMode;
            accountSecret.hidden = device;
            accountForm.querySelector('[for="account-client-secret"]').hidden = device;
            accountSecretHint.textContent = device ? "微软登录账号仅可修改名称。更新授权请重新登录微软账号。"
                : editMode ? "留空时保留现有客户端密钥" : "保存前会验证 Azure 身份与订阅访问权限";
            document.getElementById("account-save-label").textContent = device ? "保存名称" : "验证并保存";
        }

        accountModal.addEventListener("show.bs.modal", function (event) {
            var trigger = event.relatedTarget;
            if (!trigger) {
                return;
            }

            var editMode = trigger.dataset.accountMode === "edit";
            accountTitle.textContent = editMode ? "编辑 Azure 账号" : "添加 Azure 账号";
            accountForm.action = trigger.dataset.action;
            accountForm.querySelector('[name="page"]').value = trigger.dataset.page || "1";
            accountForm.querySelector('[name="per_page"]').value = trigger.dataset.pageSize || "10";
            accountForm.querySelector('[name="account"]').value = trigger.dataset.account || "";
            accountForm.querySelector('[name="client_id"]').value = trigger.dataset.clientId || "";
            accountForm.querySelector('[name="tenant_id"]').value = trigger.dataset.tenantId || "";
            accountForm.querySelector('[name="subscription_id"]').value = trigger.dataset.subscriptionId || "";
            accountForm.querySelector('[name="expected_subscription"]').value = trigger.dataset.subscriptionId || "";
            setAccountMode(editMode, trigger.dataset.authType === "device_token");
            if (accountErrors) {
                accountErrors.classList.add("d-none");
            }
        });

        accountModal.addEventListener("hidden.bs.modal", function () {
            accountSecret.value = "";
            if (accountModal.dataset.listUrl) {
                window.history.replaceState({}, "", accountModal.dataset.listUrl);
            }
        });

        if (accountModal.dataset.open === "true") {
            setAccountMode(Boolean(accountForm.elements.expected_subscription.value), accountForm.dataset.device === "yes");
            bootstrap.Modal.getOrCreateInstance(accountModal).show();
        }
    }

    var confirmModal = document.getElementById("confirm-action-modal");
    if (confirmModal) {
        var removal = document.getElementById("removal-check");
        function clearRemoval() {
            removal.hidden = removal.disabled = true;
            removal.querySelectorAll("input").forEach(function (field) { field.value = ""; });
            var gt = document.getElementById("removal-grant-token");
            if (gt) gt.disabled = true;
            var status = removal.querySelector("[data-passkey-grant-status]");
            if (status) status.textContent = "已绑定 Passkey，不可降级为密码验证。";
        }
        confirmModal.addEventListener("hidden.bs.modal", clearRemoval);
        confirmModal.addEventListener("show.bs.modal", function (event) {
            clearRemoval();
            var trigger = event.relatedTarget;
            var sourceForm = trigger ? trigger.closest("form") : null;
            if (!trigger || !sourceForm) {
                event.preventDefault();
                return;
            }

            var targetForm = document.getElementById("confirm-action-form");
            var fields = document.getElementById("confirm-action-fields");
            targetForm.action = sourceForm.action;
            var pathname = new URL(sourceForm.action).pathname;
            var matchCid = pathname.match(/^\/account\/([0-9]+)\//);
            targetForm.dataset.credentialId = matchCid ? matchCid[1] : "0";
            var deleting = /\/(vm|disk|ip)\/delete$/.test(pathname);
            removal.hidden = removal.disabled = !deleting;
            var hasInlinePw = Boolean(document.getElementById("removal-password"));
            document.getElementById("confirm-action-submit").disabled = deleting && (hasInlinePw ? false : true);
            fields.replaceChildren();
            sourceForm.querySelectorAll('input[type="hidden"]').forEach(function (input) {
                fields.appendChild(input.cloneNode(true));
            });
            document.getElementById("confirm-action-title").textContent = trigger.dataset.confirmTitle || "确认操作";
            document.getElementById("confirm-action-body").textContent = trigger.dataset.confirmBody || "确定继续执行此操作？";
            document.getElementById("confirm-action-submit").className = "btn " + (trigger.dataset.confirmClass || "btn-danger");
        });
    }

    var nsgModal = document.getElementById("nsg-rules-modal");
    if (nsgModal) {
        nsgModal.addEventListener("show.bs.modal", function (event) {
            var trigger = event.relatedTarget;
            var sourceForm = trigger ? trigger.closest("form") : null;
            if (!trigger || !sourceForm) {
                event.preventDefault();
                return;
            }
            var targetForm = document.getElementById("nsg-rules-form");
            var fields = document.getElementById("nsg-rules-hidden-fields");
            targetForm.action = sourceForm.action;
            fields.replaceChildren();
            sourceForm.querySelectorAll('input[type="hidden"]').forEach(function (input) {
                fields.appendChild(input.cloneNode(true));
            });
            document.getElementById("nsg-rules-title").textContent = trigger.dataset.nsgTitle || "配置安全组放行";
        });
        nsgModal.querySelectorAll(".nsg-modal-radio").forEach(function (radio) {
            radio.addEventListener("change", function () {
                var wrap = document.getElementById("nsg-modal-custom-wrap");
                if (wrap) wrap.classList.toggle("d-none", radio.value !== "custom");
            });
        });
    }

    var ipv6Modal = document.getElementById("ipv6-dualstack-modal");
    if (ipv6Modal) {
        ipv6Modal.addEventListener("show.bs.modal", function (event) {
            var trigger = event.relatedTarget;
            var sourceForm = trigger ? trigger.closest("form") : null;
            if (!trigger || !sourceForm) {
                event.preventDefault();
                return;
            }
            var targetForm = document.getElementById("ipv6-dualstack-form");
            var fields = document.getElementById("ipv6-dualstack-hidden-fields");
            targetForm.action = sourceForm.action;
            fields.replaceChildren();
            sourceForm.querySelectorAll('input[type="hidden"]').forEach(function (input) {
                fields.appendChild(input.cloneNode(true));
            });
            document.getElementById("ipv6-dualstack-title").textContent = trigger.dataset.ipv6Title || "双栈网络 / IPv6 配置";

            var hasV4 = trigger.dataset.hasV4 === "1";
            var hasV6 = trigger.dataset.hasV6 === "1";
            var optEnable = document.getElementById("ipv6-opt-enable");
            var optUpgrade = document.getElementById("ipv6-opt-upgrade-v4");
            var optDrop = document.getElementById("ipv6-opt-drop-v4");
            var v6Badge = document.getElementById("ipv6-has-v6-badge");
            var v4Badge = document.getElementById("ipv6-no-v4-badge");
            var v4UpgradeBadge = document.getElementById("ipv6-no-v4-upgrade-badge");
            var submitBtn = document.getElementById("ipv6-dualstack-submit");
            if (optEnable) optEnable.disabled = hasV6;
            if (v6Badge) v6Badge.classList.toggle("d-none", !hasV6);
            if (optUpgrade) optUpgrade.disabled = !hasV4;
            if (v4UpgradeBadge) v4UpgradeBadge.classList.toggle("d-none", hasV4);
            if (optDrop) optDrop.disabled = !hasV4;
            if (v4Badge) v4Badge.classList.toggle("d-none", hasV4);
            if (!hasV6 && optEnable) optEnable.checked = true;
            else if (hasV4 && optDrop) optDrop.checked = true;
            if (submitBtn) submitBtn.disabled = hasV6 && !hasV4;
        });
        var copyIpv6GuideBtn = document.getElementById("ipv6-copy-guide-btn");
        var ipv6CmdEl = document.getElementById("ipv6-dd-setup-cmd");
        if (copyIpv6GuideBtn && ipv6CmdEl) {
            copyIpv6GuideBtn.addEventListener("click", function () {
                if (navigator.clipboard && ipv6CmdEl.textContent) {
                    navigator.clipboard.writeText(ipv6CmdEl.textContent.trim()).then(function () {
                        showAppToast("已复制 Debian 开启 DHCPv6 与 IPv6 DNS 命令");
                    });
                }
            });
        }
    }

    var taskDetailModal = document.getElementById("task-detail-modal");
    if (taskDetailModal) {
        var copyDetailBtn = document.getElementById("task-detail-copy-btn");
        if (copyDetailBtn) {
            copyDetailBtn.addEventListener("click", function () {
                var rawEl = document.getElementById("task-detail-content");
                var text = copyDetailBtn.dataset.copyText || (rawEl ? rawEl.textContent : "");
                if (navigator.clipboard && text) {
                    navigator.clipboard.writeText(text).then(function () {
                        showAppToast("已复制任务排查详情");
                    });
                }
            });
        }
        taskDetailModal.addEventListener("show.bs.modal", function (event) {
            var trigger = event.relatedTarget;
            if (!trigger || trigger.disabled) {
                event.preventDefault();
                return;
            }
            var rawDetail = trigger.dataset.taskDetail || "暂无任务详情";
            document.getElementById("task-detail-content").textContent = rawDetail;

            var metaEl = document.getElementById("task-detail-meta");
            var hintEl = document.getElementById("task-detail-hint");
            var billEl = document.getElementById("task-detail-billing");
            var stepsEl = document.getElementById("task-detail-steps");
            var auditRaw = trigger.dataset.taskAudit;
            var audit = null;
            if (auditRaw) {
                try { audit = JSON.parse(auditRaw); } catch (e) { audit = null; }
            }
            var rowTargetEl = trigger.closest("tr") ? trigger.closest("tr").querySelector(".log-vm-value") : null;
            var taskTarget = (audit && audit.target) || (rowTargetEl ? rowTargetEl.textContent.trim() : "");
            if (metaEl) {
                metaEl.replaceChildren();
                if (trigger.dataset.taskAction || taskTarget) {
                    metaEl.className = "small mb-3 p-2 rounded-3 bg-light border d-flex flex-wrap gap-3";
                    [
                        ["操作", trigger.dataset.taskAction],
                        ["目标", taskTarget],
                        ["状态", trigger.dataset.taskStatus],
                        ["耗时", (trigger.dataset.taskDuration || "0") + " 秒"],
                        ["账号", trigger.dataset.taskAccount],
                        ["发起时间", trigger.dataset.taskTime]
                    ].forEach(function (pair) {
                        if (!pair[1]) return;
                        var sp = document.createElement("span");
                        sp.innerHTML = "<strong class=\"text-dark\">" + pair[0] + "：</strong>";
                        sp.append(pair[1]);
                        metaEl.appendChild(sp);
                    });
                } else {
                    metaEl.classList.add("d-none");
                }
            }
            if (hintEl) {
                hintEl.replaceChildren();
                if (audit && audit.hint) {
                    hintEl.className = "alert alert-warning py-2 px-3 small mb-3";
                    var hStrong = document.createElement("strong");
                    hStrong.textContent = "排查建议：";
                    hintEl.append(hStrong, audit.hint);
                } else {
                    hintEl.classList.add("d-none");
                }
            }
            if (billEl) {
                billEl.replaceChildren();
                if (audit && audit.billing_impact) {
                    var b = audit.billing_impact;
                    var sym = b.currency_symbol || "$";
                    billEl.className = "alert alert-success py-2 px-3 small mb-3";
                    var bStrong = document.createElement("strong");
                    bStrong.textContent = "账单联动核验：";
                    var bTxt = "已同步更新本地库存与预算快照（" + sym + Number(b.before_monthly || 0).toFixed(2) + "/月 → " + sym + Number(b.after_monthly || 0).toFixed(2) + "/月";
                    if (Number(b.saved_monthly || 0) > 0) bTxt += "，预计每月省 " + sym + Number(b.saved_monthly).toFixed(2);
                    bTxt += "）。微软 Cost Management 实际账单延迟约 4–24h 停止累计。";
                    billEl.append(bStrong, bTxt);
                } else {
                    billEl.classList.add("d-none");
                }
            }
            if (stepsEl) {
                stepsEl.replaceChildren();
                if (audit && Array.isArray(audit.steps) && audit.steps.length) {
                    stepsEl.className = "mb-3 border rounded-3 p-2 bg-white small";
                    var stTitle = document.createElement("div");
                    stTitle.className = "fw-semibold text-body-secondary mb-2";
                    stTitle.textContent = "执行步骤与核查轨迹";
                    stepsEl.appendChild(stTitle);
                    audit.steps.forEach(function (st, idx) {
                        var row = document.createElement("div");
                        row.className = "d-flex align-items-start gap-2 py-1 border-top";
                        var badge = document.createElement("span");
                        badge.className = "badge " + (st.status === "ok" ? "text-bg-success" : (st.status === "fail" ? "text-bg-danger" : "text-bg-secondary"));
                        badge.textContent = st.status === "ok" ? "通过" : (st.status === "fail" ? "失败" : "进行中");
                        var body = document.createElement("div");
                        body.className = "flex-grow-1";
                        var head = document.createElement("div");
                        head.className = "fw-semibold";
                        head.textContent = (idx + 1) + ". " + (st.stage || "步骤") + (st.at ? (" (" + st.at + ")") : "");
                        var note = document.createElement("div");
                        note.className = "text-body-secondary";
                        note.textContent = st.note || "";
                        body.append(head, note);
                        row.append(badge, body);
                        stepsEl.appendChild(row);
                    });
                } else {
                    stepsEl.classList.add("d-none");
                }
            }
            var receiptLink = document.getElementById("task-detail-receipt-link");
            if (receiptLink) {
                if (trigger.dataset.taskReceiptUrl) {
                    receiptLink.href = trigger.dataset.taskReceiptUrl;
                    receiptLink.classList.remove("d-none");
                } else {
                    receiptLink.classList.add("d-none");
                    receiptLink.href = "#";
                }
            }
            if (copyDetailBtn) {
                copyDetailBtn.classList.remove("d-none");
                copyDetailBtn.dataset.copyText = rawDetail;
            }
        });
    }

    var azureLoginModal = document.getElementById("azure-login-modal");
    if (azureLoginModal) {
        var csrfMeta = document.querySelector('meta[name="csrf-token"]');
        var csrfHeader = csrfMeta ? csrfMeta.getAttribute("content") : "";
        var startBtn = document.getElementById("azure-login-start-btn");
        var codeStep = document.getElementById("azure-login-step-code");
        var subsStep = document.getElementById("azure-login-step-subs");
        var errorBox = document.getElementById("azure-login-error");
        var codeText = document.getElementById("azure-device-code");
        var copyBtn = document.getElementById("azure-copy-code-btn");
        var verifyLink = document.getElementById("azure-verify-link");
        var pollStatus = document.getElementById("azure-login-poll-status");
        var accountBanner = document.getElementById("azure-login-account-banner");
        var subsList = document.getElementById("azure-login-subs-list");
        var importBtn = document.getElementById("azure-login-import-btn");
        var tenantInput = document.getElementById("azure-login-tenant");
        var requireMfaEl = document.getElementById("azure-login-require-mfa");
        var activeFlowId = null;
        var pollTimer = null;

        function resetAzureLoginUi() {
            if (pollTimer) {
                window.clearTimeout(pollTimer);
                pollTimer = null;
            }
            activeFlowId = null;
            codeStep.classList.add("d-none");
            subsStep.classList.add("d-none");
            errorBox.classList.add("d-none");
            importBtn.classList.add("d-none");
            startBtn.disabled = false;
            subsList.replaceChildren();
        }

        function showLoginError(msg) {
            errorBox.textContent = msg;
            errorBox.classList.remove("d-none");
        }

        function pollDeviceLogin() {
            if (!activeFlowId) {
                return;
            }
            var statusUrl = azureLoginModal.dataset.statusUrlTemplate.replace("__FLOW__", activeFlowId);
            fetch(statusUrl, { cache: "no-store" })
                .then(function (r) { return readPanelJson(r).then(function (d) { return { ok: r.ok, data: d }; }); })
                .then(function (res) {
                    if (!res.ok) {
                        throw new Error(res.data.error || "查询登录状态失败");
                    }
                    var data = res.data;
                    if (data.status === "pending") {
                        pollTimer = window.setTimeout(pollDeviceLogin, 5000);
                        return;
                    }
                    if (data.status === "failed") {
                        var errText = data.error || "登录失败，请重新生成登录码";
                        if (requireMfaEl && requireMfaEl.checked && /interaction_required|50076|50079|mfa|claims/i.test(errText)) {
                            errText += " —— 提示：请确认该微软账号已开启 Authenticator 等双重验证；若暂仅用于查询余额与账单，可取消勾选上方的 MFA 选项后重试。";
                        }
                        showLoginError(errText);
                        codeStep.classList.add("d-none");
                        startBtn.disabled = false;
                        return;
                    }
                    codeStep.classList.add("d-none");
                    subsStep.classList.remove("d-none");
                    accountBanner.textContent = "已登录：" + (data.account_label || "Microsoft Account") + "，共发现 " + (data.subscriptions || []).length + " 个订阅";
                    if (data.has_mfa === false) {
                        var mfaWarn = document.createElement("div");
                        mfaWarn.className = "mt-1 text-danger fw-semibold";
                        mfaWarn.textContent = "注意：当前令牌未检测到 MFA 二次验证（仅可查询余额/账单；开机或修改资源会被微软 RequestDisallowedByAzure 拦截，请开启双重验证并勾选“要求通过 MFA”或用无痕窗口重登）。";
                        accountBanner.appendChild(mfaWarn);
                    }
                    subsList.replaceChildren();
                    (data.subscriptions || []).forEach(function (sub, idx) {
                        var row = document.createElement("label");
                        row.className = "border rounded p-2 d-flex align-items-start gap-2 bg-light";
                        var cb = document.createElement("input");
                        cb.type = "checkbox";
                        cb.className = "form-check-input mt-1";
                        cb.checked = true;
                        cb.value = sub.subscription_id;
                        cb.dataset.displayName = sub.display_name || "";
                        var body = document.createElement("div");
                        body.className = "flex-grow-1 small";
                        var title = document.createElement("div");
                        title.className = "fw-semibold d-flex align-items-center gap-2 flex-wrap";
                        title.textContent = sub.display_name + (sub.is_student ? " [Azure 100 学生订阅]" : "");
                        var meta = document.createElement("div");
                        meta.className = "text-body-secondary font-monospace";
                        meta.textContent = sub.subscription_id + " · " + (sub.quota_id || sub.state || "");
                        var alias = document.createElement("input");
                        alias.type = "text";
                        alias.className = "form-control form-control-sm mt-1";
                        alias.placeholder = "自定义账号显示名";
                        alias.value = sub.display_name + (data.account_label ? " (" + data.account_label.split("@")[0] + ")" : "");
                        alias.dataset.aliasFor = sub.subscription_id;
                        body.appendChild(title);
                        body.appendChild(meta);
                        body.appendChild(alias);
                        row.appendChild(cb);
                        row.appendChild(body);
                        subsList.appendChild(row);
                    });
                    if ((data.subscriptions || []).length > 0) {
                        importBtn.classList.remove("d-none");
                    } else {
                        showLoginError("当前微软账号下未找到可用 Azure 订阅，请确认已激活订阅或切换租户 ID");
                    }
                    startBtn.disabled = false;
                })
                .catch(function (err) {
                    showLoginError(err.message || "网络错误");
                    startBtn.disabled = false;
                });
        }

        azureLoginModal.addEventListener("hidden.bs.modal", resetAzureLoginUi);

        startBtn.addEventListener("click", function () {
            resetAzureLoginUi();
            startBtn.disabled = true;
            fetch(azureLoginModal.dataset.startUrl, {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    "X-CSRFToken": csrfHeader
                },
                body: JSON.stringify({
                    tenant_id: tenantInput.value.trim() || "common",
                    require_mfa: Boolean(requireMfaEl && requireMfaEl.checked)
                })
            })
                .then(function (r) { return readPanelJson(r).then(function (d) { return { ok: r.ok, data: d }; }); })
                .then(function (res) {
                    if (!res.ok) {
                        throw new Error(res.data.error || "生成登录码失败");
                    }
                    activeFlowId = res.data.flow_id;
                    codeText.textContent = res.data.user_code;
                    verifyLink.href = res.data.verification_uri || "https://microsoft.com/devicelogin";
                    codeStep.classList.remove("d-none");
                    pollStatus.innerHTML = '<span class="spinner-border spinner-border-sm me-1" aria-hidden="true"></span>等待你在浏览器中完成登录…';
                    pollTimer = window.setTimeout(pollDeviceLogin, 5000);
                })
                .catch(function (err) {
                    showLoginError(err.message || "生成登录码失败");
                    startBtn.disabled = false;
                });
        });

        copyBtn.addEventListener("click", function () {
            if (navigator.clipboard && codeText.textContent) {
                navigator.clipboard.writeText(codeText.textContent.trim()).then(function () {
                    showAppToast("登录码已复制：" + codeText.textContent.trim());
                });
            }
        });

        importBtn.addEventListener("click", function () {
            var checked = [];
            subsList.querySelectorAll('input[type="checkbox"]:checked').forEach(function (cb) {
                var aliasInput = subsList.querySelector('input[data-alias-for="' + cb.value + '"]');
                checked.push({
                    subscription_id: cb.value,
                    account: aliasInput ? aliasInput.value.trim() : ""
                });
            });
            if (!checked.length) {
                showLoginError("请至少勾选一个订阅");
                return;
            }
            importBtn.disabled = true;
            fetch(azureLoginModal.dataset.importUrl, {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    "X-CSRFToken": csrfHeader
                },
                body: JSON.stringify({ flow_id: activeFlowId, subscriptions: checked })
            })
                .then(function (r) { return readPanelJson(r).then(function (d) { return { ok: r.ok, data: d }; }); })
                .then(function (res) {
                    if (!res.ok) {
                        throw new Error(res.data.error || "导入失败");
                    }
                    window.location.assign('/fleet');
                })
                .catch(function (err) {
                    showLoginError(err.message || "导入失败");
                    importBtn.disabled = false;
                });
        });
    }
});
