// Bootstrap for building a kit's SynthDefs: sclang build_kit.scd KIT.scd OUTDIR
// Run directly, sclang hangs silently on a parse error in KIT.scd; compiling it
// here first lets us print the error and exit non-zero instead.
(
var path = thisProcess.argv[0], fn;
~buildDir = thisProcess.argv[1];
fn = thisProcess.interpreter.compileFile(path);
if (fn.isNil) {
    "m: parse error in %\n".postf(path);
    1.exit;
} {
    try { fn.value; 0.exit } { |err| err.reportError; 1.exit };
};
)
