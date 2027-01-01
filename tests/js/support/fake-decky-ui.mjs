// @decky/ui as src/ imports it, read from the DFL a test sets, as the build reads
// Decky's global: at each use.

const use = (name) => (...args) => globalThis.DFL[name](...args);

export const findSP = use("findSP");
export const getReactRoot = use("getReactRoot");
export const showModal = use("showModal");
export const Navigation = new Proxy({}, { get: (_, key) => globalThis.DFL.Navigation?.[key] });
export const GamepadButton = { BUMPER_LEFT: 5, BUMPER_RIGHT: 6, DIR_LEFT: 11, DIR_RIGHT: 12 };
export const NavEntryPositionPreferences = { MAINTAIN_X: 2, PREFERRED_CHILD: 4 };
export const staticClasses = {};

// Components are only handed to createElement, which the tests' SP_REACT gives back.
export const ButtonItem = "ButtonItem";
export const ConfirmModal = "ConfirmModal";
export const DialogButton = "DialogButton";
export const Dropdown = "Dropdown";
export const DropdownItem = "DropdownItem";
export const Field = "Field";
export const Focusable = "Focusable";
export const ModalRoot = "ModalRoot";
export const PanelSection = "PanelSection";
export const PanelSectionRow = "PanelSectionRow";
export const ScrollPanelGroup = "ScrollPanelGroup";
export const SliderField = "SliderField";
export const ToggleField = "ToggleField";
