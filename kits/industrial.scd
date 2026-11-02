// Industrial kit: SynthDefs for the drum render.
//
// Built by `m render` when this file is newer than the build: it runs this file
// through tools/m/render/build_kit.scd, which sets ~buildDir and exits sclang.
// Rendering itself doesn't use sclang: Python writes an NRT score for scsynth -N.
//
// Every voice takes the same controls, set per hit from the song:
//   out  bus      amp  linear gain (velocity curve + lane gain)
//   vel  0..1     raw velocity: ghosts are darker, accents brighter
//   pan  -1..1    vary -1..1 per-hit variation (deterministic, "round robin")
//   seed int      reseeds the noise generators, so renders are reproducible
// OffsetOut keeps hits sample-accurate inside a control block.

(
var dir = ~buildDir ?? (thisProcess.nowExecutingPath.dirname +/+ "build/industrial");
var defs = [

    // Kick: click transient + saturated pitch-swept sine sub.
    SynthDef(\ind_kick, { |out = 0, amp = 0.5, vel = 0.8, pan = 0, vary = 0, seed = 0|
        var rs = RandSeed.ir(1, seed);   // reproducible noise
        var bright = vel.linlin(0, 1, 0.4, 1);
        var penv = EnvGen.ar(Env([4, 1], [0.045], -6));
        var freq = 46 * (1 + (vary * 0.015));
        var body = SinOsc.ar(freq * penv, 0.5pi)
            * EnvGen.ar(Env.perc(0.001, 0.42, 1, -5));
        var click = HPF.ar(WhiteNoise.ar, 1800) * EnvGen.ar(Env.perc(0.0005, 0.012)) * 0.6 * bright
            + (SinOsc.ar(1800) * EnvGen.ar(Env.perc(0, 0.004)) * 0.4 * bright);
        var sig = (body * 2.5).tanh + click;
        sig = sig * EnvGen.ar(Env.linen(0, 0.5, 0.03), doneAction: 2);
        OffsetOut.ar(out, Pan2.ar(sig, pan, amp));
    }),

    // Snare: two detuned body tones + distorted 909-style noise burst.
    SynthDef(\ind_snare, { |out = 0, amp = 0.5, vel = 0.8, pan = 0, vary = 0, seed = 0|
        var rs = RandSeed.ir(1, seed);   // reproducible noise
        var bright = vel.linlin(0, 1, 0.3, 1);
        var tone = SinOsc.ar([185, 330] * (1 + (vary * 0.02)) * EnvGen.ar(Env([1.6, 1], [0.02])))
            .sum * EnvGen.ar(Env.perc(0.001, 0.09)) * 0.5;
        var noise = BPF.ar(WhiteNoise.ar, 2500 + (vary * 300) * bright, 1.2)
            + HPF.ar(WhiteNoise.ar, 6000 * bright, bright * 0.4);
        var sig;
        noise = noise * EnvGen.ar(Env.perc(0.001, vel.linlin(0, 1, 0.08, 0.22), 1, -4));
        sig = ((tone + noise) * vel.linlin(0, 1, 1.5, 4)).tanh;
        sig = sig * EnvGen.ar(Env.linen(0, 0.3, 0.02), doneAction: 2);
        OffsetOut.ar(out, Pan2.ar(sig, pan, amp));
    }),

    // Hat: metallic square cluster + high noise, very short.
    SynthDef(\ind_hat, { |out = 0, amp = 0.5, vel = 0.8, pan = 0, vary = 0, seed = 0|
        var rs = RandSeed.ir(1, seed);   // reproducible noise
        var ratios = [1, 1.342, 1.2312, 1.6532, 1.9523, 2.1523];
        var metal = Pulse.ar(ratios * 320 * (1 + (vary * 0.01))).sum * 0.15;
        var sig = HPF.ar(metal + WhiteNoise.ar(0.5), 7000 + (vel * 2000));
        sig = sig * EnvGen.ar(Env.perc(0.0005, vel.linlin(0, 1, 0.025, 0.06), 1, -6), doneAction: 2);
        OffsetOut.ar(out, Pan2.ar(sig, pan, amp));
    }),

    // Tom: pitched sine sweep with a little noise. `freq` set by the kit per lane.
    SynthDef(\ind_tom, { |out = 0, amp = 0.5, vel = 0.8, pan = 0, vary = 0, seed = 0, freq = 110|
        var rs = RandSeed.ir(1, seed);   // reproducible noise
        var f = freq * (1 + (vary * 0.01)) * EnvGen.ar(Env([1.5, 1], [0.05], -4));
        var sig = SinOsc.ar(f, 0.5pi) * EnvGen.ar(Env.perc(0.001, 0.35, 1, -4));
        sig = sig + (BPF.ar(WhiteNoise.ar, f * 4, 0.5) * EnvGen.ar(Env.perc(0.001, 0.04)) * 0.4);
        sig = (sig * 1.8).tanh * EnvGen.ar(Env.linen(0, 0.4, 0.02), doneAction: 2);
        OffsetOut.ar(out, Pan2.ar(sig, pan, amp));
    }),

    // Noise: industrial hit. Inharmonic FM clang + bit-crushed noise.
    SynthDef(\ind_noise, { |out = 0, amp = 0.5, vel = 0.8, pan = 0, vary = 0, seed = 0|
        var rs = RandSeed.ir(1, seed);   // reproducible noise
        var mod = SinOsc.ar(137.3 * (1 + (vary * 0.05))) * 900 * EnvGen.ar(Env.perc(0.001, 0.3));
        var clang = SinOsc.ar(211 + mod) * EnvGen.ar(Env.perc(0.001, 0.6, 1, -5));
        var crush = Latch.ar(WhiteNoise.ar, Impulse.ar(4000 + (vary * 1500))).round(0.25)
            * EnvGen.ar(Env.perc(0.001, 0.25, 1, -3)) * 0.5;
        var sig = LPF.ar((clang + crush) * 2, 9000).tanh;
        sig = sig * EnvGen.ar(Env.linen(0, 0.7, 0.05), doneAction: 2);
        OffsetOut.ar(out, Pan2.ar(sig, pan, amp));
    }),

    // Synth blip: short detuned saw stab, for percussive `synth` lanes.
    SynthDef(\ind_blip, { |out = 0, amp = 0.5, vel = 0.8, pan = 0, vary = 0, seed = 0, freq = 82.4|
        var rs = RandSeed.ir(1, seed);   // reproducible noise
        var sig = Saw.ar(freq * [1, 1.006, 2.002]).sum * 0.4;
        sig = RLPF.ar(sig, EnvGen.ar(Env([200, 4000 * vel.max(0.3), 300], [0.003, 0.15], -4)), 0.3);
        sig = (sig * 1.5).tanh * EnvGen.ar(Env.perc(0.002, 0.25), doneAction: 2);
        OffsetOut.ar(out, Pan2.ar(sig, pan, amp));
    }),
];

File.mkdir(dir);
defs.do { |d| d.writeDefFile(dir) };
"wrote % SynthDefs to %\n".postf(defs.size, dir);
)
