// How src/ modules import each other: no cycle, and only from lower layers, by the
// number each module's first line gives. Read from the sources, imports of types
// aside, as they are gone once built.

import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { test } from "node:test";

const SRC = new URL("../../src/", import.meta.url);
const modules = readdirSync(SRC).filter((name) => /\.tsx?$/.test(name) && !name.endsWith(".d.ts"));
const name = (file) => file.replace(/\.tsx?$/, "");
const sources = new Map(modules.map((file) => [name(file), readFileSync(new URL(file, SRC), "utf8")]));

function importsOf(source) {
    const found = [];
    for (const [, what, from] of source.matchAll(/^import\s+(type\s+)?[^;]*?from\s+"\.\/([^"]+)";/gms)) {
        if (!what) found.push(from);
    }
    return found;
}

const graph = new Map([...sources].map(([module, source]) => [module, importsOf(source)]));
const layer = new Map([...sources].map(([module, source]) => [module, Number(/^\/\/ Layer (\d+):/.exec(source)?.[1])]));

test("every module imported is there", () => {
    for (const [module, imports] of graph) {
        for (const imported of imports) assert.ok(graph.has(imported), `${module} imports ${imported}`);
    }
});

test("no module imports itself by way of others", () => {
    const done = new Set();
    const path = [];
    const visit = (module) => {
        const at = path.indexOf(module);
        assert.equal(at, -1, `cycle: ${[...path.slice(at), module].join(" -> ")}`);
        if (done.has(module)) return;
        path.push(module);
        for (const imported of graph.get(module)) visit(imported);
        path.pop();
        done.add(module);
    };
    for (const module of graph.keys()) visit(module);
});

test("modules import only from lower layers", () => {
    for (const [module, imports] of graph) {
        assert.ok(layer.get(module) > 0, `${module} names no layer`);
        for (const imported of imports) {
            // Within layer 6, the list opens the player.
            if (module === "recordings" && imported === "player") continue;
            assert.ok(layer.get(imported) < layer.get(module), `${module} imports ${imported}`);
        }
    }
});
