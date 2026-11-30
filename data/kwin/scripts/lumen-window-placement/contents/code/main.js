// SPDX-License-Identifier: GPL-3.0-only
// KWin reads the script group from its in-memory configuration on each new window.
workspace.windowAdded.connect(function (window) {
    if (!window.normalWindow || window.dialog || window.transient || window.specialWindow
        || !window.moveableAcrossScreens || !window.resourceClass) return;

    const raw = readConfig("Placements", "[]");
    if (typeof raw !== "string" || raw === "[]" || raw.length > 65536) return;
    let rows;
    try {
        rows = JSON.parse(raw);
    } catch (_) {
        return;
    }
    if (!Array.isArray(rows) || rows.length > 128) return;
    const rules = rows.filter(row => row && row.app === window.resourceClass);
    if (rules.length !== 1) return;
    const target = rules[0].output;
    if (!target || typeof target.name !== "string" || !target.name
        || typeof target.manufacturer !== "string" || typeof target.model !== "string"
        || typeof target.serial !== "string") return;

    const matches = workspace.screens.filter(output => output.name && output.name !== "Placeholder-1"
        && output.manufacturer === target.manufacturer && output.model === target.model
        && output.serialNumber === target.serial && (target.serial !== "" || output.name === target.name));
    if (matches.length === 1 && window.output !== matches[0]) {
        workspace.sendClientToScreen(window, matches[0]);
    }
});
