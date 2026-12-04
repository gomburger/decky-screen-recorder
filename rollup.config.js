// dist/index.js, the one file Decky loads, from src/, with Decky's own preset as
// its plugin template has it. The output is meant to read as the source does: the
// preset neither minifies nor lowers modern syntax, which Steam's engine runs.
// The preset also writes dist/index.js.map, shipped with it. Type errors stop the
// build (noEmitOnError in tsconfig.json), as the preset's TypeScript step only
// warns of them otherwise.
import deckyPlugin from "@decky/rollup";

export default deckyPlugin({});
