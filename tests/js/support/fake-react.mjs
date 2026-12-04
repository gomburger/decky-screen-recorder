// react as src/ imports it, read from the SP_REACT a test sets, as the build reads
// Steam's global: at each use.

const use = (name) => (...args) => globalThis.SP_REACT[name](...args);

export const createElement = use("createElement");
export const useCallback = use("useCallback");
export const useEffect = use("useEffect");
export const useLayoutEffect = use("useLayoutEffect");
export const useRef = use("useRef");
export const useState = use("useState");
export const Fragment = "Fragment";
