// SPDX-License-Identifier: GPL-3.0-only
// The native requester binds the unique D-Bus destination. Query logical outputs as KWin sees them.
const outputs = workspace.screens.map(output => ({
    name: output.name,
    manufacturer: output.manufacturer,
    model: output.model,
    serial: output.serialNumber
}));
callDBus(lumenQuery[0], "/Outputs", "org.lumen.WindowPlacement", "Inventory", JSON.stringify(outputs));
// The temporary instance also cleans itself up if the requester exits before reading its reply.
callDBus("org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting", "unloadScript", lumenQuery[1]);
