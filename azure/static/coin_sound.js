(function () {
    "use strict";

    let enabled = true;
    try { enabled = localStorage.getItem("azure_mgr_coin_sound") !== "0"; } catch {}
    let userInteracted = false;
    let audioCtx = null;
    let audioUrl = "";
    let rawBytesPromise = null;
    let decodedBuffer = null;
    let decodePromise = null;
    let trimWindow = { start: 0, dur: 0 };
    let activeSource = null;
    let fallbackAudio = null;

    document.addEventListener("pointerdown", function () { userInteracted = true; }, { passive: true });
    document.addEventListener("keydown", function () { userInteracted = true; }, { passive: true });

    function detectAudioTrimWindow(audioBuf) {
        const sr = audioBuf.sampleRate || 44100;
        const channels = [];
        for (let c = 0; c < audioBuf.numberOfChannels; c++) {
            channels.push(audioBuf.getChannelData(c));
        }
        const len = audioBuf.length;
        let maxPeak = 0;
        for (let i = 0; i < len; i += 4) {
            for (let c = 0; c < channels.length; c++) {
                const v = Math.abs(channels[c][i]);
                if (v > maxPeak) maxPeak = v;
            }
        }
        const startThresh = Math.max(0.05, maxPeak * 0.14);
        let startIdx = 0;
        for (let i = 0; i < len; i++) {
            let peak = 0;
            for (let c = 0; c < channels.length; c++) {
                const v = Math.abs(channels[c][i]);
                if (v > peak) peak = v;
            }
            if (peak >= startThresh) {
                startIdx = i;
                break;
            }
        }
        let endIdx = len - 1;
        for (let i = len - 1; i > startIdx; i--) {
            let peak = 0;
            for (let c = 0; c < channels.length; c++) {
                const v = Math.abs(channels[c][i]);
                if (v > peak) peak = v;
            }
            if (peak >= 0.004) {
                endIdx = i;
                break;
            }
        }
        const startSec = Math.max(0, (startIdx / sr) - 0.02);
        const endSec = Math.min(audioBuf.duration, (endIdx / sr) + 0.06);
        return { start: startSec, dur: Math.max(0.25, endSec - startSec) };
    }

    function ensureContext() {
        const Ctor = window.AudioContext || window.webkitAudioContext;
        if (!Ctor) return null;
        if (!audioCtx) audioCtx = new Ctor();
        if (audioCtx.state === "suspended") audioCtx.resume();
        return audioCtx;
    }

    function playDecodedBuffer() {
        if (!decodedBuffer || !audioCtx) return false;
        try {
            if (activeSource) {
                try { activeSource.stop(); } catch (e) {}
            }
            const src = audioCtx.createBufferSource();
            const gain = audioCtx.createGain();
            src.buffer = decodedBuffer;
            gain.gain.setValueAtTime(0.65, audioCtx.currentTime);
            src.connect(gain);
            gain.connect(audioCtx.destination);
            src.start(0, trimWindow.start, trimWindow.dur);
            activeSource = src;
            return true;
        } catch (e) {
            return false;
        }
    }

    function playSynthFallback() {
        const ctx = ensureContext();
        if (!ctx) return;
        const nowT = ctx.currentTime;
        const partials = [
            { f: 2290, a: 0.045, d: 0.30 },
            { f: 3425, a: 0.032, d: 0.25 },
            { f: 4910, a: 0.020, d: 0.18 }
        ];
        partials.forEach(function (p) {
            const o = ctx.createOscillator();
            const g = ctx.createGain();
            o.type = "sine";
            o.frequency.setValueAtTime(p.f, nowT);
            g.gain.setValueAtTime(0.0001, nowT);
            g.gain.exponentialRampToValueAtTime(p.a, nowT + 0.004);
            g.gain.exponentialRampToValueAtTime(0.0001, nowT + p.d);
            o.connect(g);
            g.connect(ctx.destination);
            o.start(nowT);
            o.stop(nowT + p.d + 0.02);
        });
    }

    function init(url) {
        audioUrl = url || "";
        if (audioUrl && !rawBytesPromise) {
            rawBytesPromise = fetch(audioUrl)
                .then(function (r) { return r.ok ? r.arrayBuffer() : null; })
                .catch(function () { return null; });
        }
    }

    function play(chipEl) {
        if (chipEl) {
            chipEl.classList.remove("is-chime");
            void chipEl.offsetWidth;
            chipEl.classList.add("is-chime");
            setTimeout(function () { chipEl.classList.remove("is-chime"); }, 300);
        }
        if (!enabled || !userInteracted) return;
        const ctx = ensureContext();
        if (audioUrl && ctx) {
            if (decodedBuffer && playDecodedBuffer()) return;
            if (!decodePromise && rawBytesPromise) {
                decodePromise = rawBytesPromise
                    .then(function (ab) { return ab ? ctx.decodeAudioData(ab.slice(0)) : null; })
                    .then(function (buf) {
                        if (!buf) return false;
                        decodedBuffer = buf;
                        trimWindow = detectAudioTrimWindow(buf);
                        return true;
                    })
                    .catch(function () { return false; });
            }
            if (decodePromise) {
                decodePromise.then(function (ok) {
                    if (!enabled) return;
                    if (ok && playDecodedBuffer()) return;
                    if (!fallbackAudio) fallbackAudio = new Audio(audioUrl);
                    fallbackAudio.currentTime = 0;
                    fallbackAudio.volume = 0.65;
                    fallbackAudio.play().catch(playSynthFallback);
                });
                return;
            }
        }
        playSynthFallback();
    }

    function toggle() {
        userInteracted = true;
        enabled = !enabled;
        try { localStorage.setItem("azure_mgr_coin_sound", enabled ? "1" : "0"); } catch {}
        return enabled;
    }

    function playPrintTick() {
        if (!enabled || !userInteracted) return;
        const ctx = ensureContext();
        if (!ctx) return;
        try {
            const nowT = ctx.currentTime;
            const pitchScale = 0.97 + Math.random() * 0.06;

            // Clean dry mechanical typebar click + crystalline metallic micro-ping (no static noise)
            const snap = ctx.createOscillator();
            const snapGain = ctx.createGain();
            snap.type = "sine";
            snap.frequency.setValueAtTime(1920 * pitchScale, nowT);
            snap.frequency.exponentialRampToValueAtTime(760, nowT + 0.009);
            snapGain.gain.setValueAtTime(0.055, nowT);
            snapGain.gain.exponentialRampToValueAtTime(0.0001, nowT + 0.012);
            snap.connect(snapGain);
            snapGain.connect(ctx.destination);
            snap.start(nowT);
            snap.stop(nowT + 0.014);

            [
                { f: 2793 * pitchScale, a: 0.044, d: 0.065 },
                { f: 5586 * pitchScale, a: 0.020, d: 0.042 }
            ].forEach(function (p) {
                const o = ctx.createOscillator();
                const g = ctx.createGain();
                o.type = "sine";
                o.frequency.setValueAtTime(p.f, nowT);
                g.gain.setValueAtTime(0.0001, nowT);
                g.gain.exponentialRampToValueAtTime(p.a, nowT + 0.0015);
                g.gain.exponentialRampToValueAtTime(0.0001, nowT + p.d);
                o.connect(g);
                g.connect(ctx.destination);
                o.start(nowT);
                o.stop(nowT + p.d + 0.01);
            });
        } catch (e) {}
    }

    function playPrintFinish() {
        if (!enabled || !userInteracted) return;
        const ctx = ensureContext();
        if (!ctx) return;
        try {
            const nowT = ctx.currentTime;
            // Pure RE4-style crystalline brass typewriter margin bell ("叮——")
            const clapper = ctx.createOscillator();
            const clapperGain = ctx.createGain();
            clapper.type = "sine";
            clapper.frequency.setValueAtTime(2950, nowT);
            clapper.frequency.exponentialRampToValueAtTime(1400, nowT + 0.008);
            clapperGain.gain.setValueAtTime(0.065, nowT);
            clapperGain.gain.exponentialRampToValueAtTime(0.0001, nowT + 0.011);
            clapper.connect(clapperGain);
            clapperGain.connect(ctx.destination);
            clapper.start(nowT);
            clapper.stop(nowT + 0.014);

            [
                { f: 2093, a: 0.110, d: 0.56 },
                { f: 4186, a: 0.056, d: 0.38 },
                { f: 6279, a: 0.024, d: 0.22 }
            ].forEach(function (p) {
                const o = ctx.createOscillator();
                const g = ctx.createGain();
                o.type = "sine";
                o.frequency.setValueAtTime(p.f, nowT);
                g.gain.setValueAtTime(0.0001, nowT);
                g.gain.exponentialRampToValueAtTime(p.a, nowT + 0.002);
                g.gain.exponentialRampToValueAtTime(0.0001, nowT + p.d);
                o.connect(g);
                g.connect(ctx.destination);
                o.start(nowT);
                o.stop(nowT + p.d + 0.02);
            });
        } catch (e) {}
    }

    window.AzureCoinSound = {
        init: init,
        play: play,
        playPrintTick: playPrintTick,
        playPrintFinish: playPrintFinish,
        toggle: toggle,
        isEnabled: function () { return enabled; }
    };
})();
