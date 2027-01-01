// Lets Node run src/*.ts as it is: Node strips the types itself, and these hooks find
// the modules as the bundler does, by names without .ts, with stand-ins for
// @decky/api, which needs Decky's loader in the page, and for @decky/ui, react and
// react-dom, which the build reads from the globals Decky and Steam put in the page.
// The panel speaks English here, whatever the system's language is.

import { existsSync } from "node:fs";
import { registerHooks } from "node:module";
import { fileURLToPath } from "node:url";

const FAKES = {
    "@decky/api": new URL("./fake-decky-api.mjs", import.meta.url).href,
    "@decky/ui": new URL("./fake-decky-ui.mjs", import.meta.url).href,
    "react": new URL("./fake-react.mjs", import.meta.url).href,
    "react-dom": new URL("./fake-react-dom.mjs", import.meta.url).href,
};

Object.defineProperty(globalThis, "navigator", { value: { language: "en-US" }, configurable: true, writable: true });

registerHooks({
    resolve(specifier, context, nextResolve) {
        if (Object.hasOwn(FAKES, specifier)) return { url: FAKES[specifier], shortCircuit: true };
        if (specifier.startsWith(".") && /\.tsx?$/.test(context.parentURL ?? "") && !/\.[cm]?[jt]sx?$/.test(specifier)) {
            const url = new URL(specifier + ".ts", context.parentURL);
            if (existsSync(fileURLToPath(url))) return { url: url.href, shortCircuit: true };
        }
        return nextResolve(specifier, context);
    },
});
