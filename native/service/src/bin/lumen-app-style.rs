#[path = "../theme_library.rs"]
mod theme_library;

#[path = "../theme_selection.rs"]
mod theme_selection;

#[path = "lumen-app-style/gtk.rs"]
mod gtk;

#[path = "lumen-app-style/placements.rs"]
mod placements;

#[path = "lumen-app-style/rules.rs"]
mod rules;

#[path = "lumen-app-style/layouts.rs"]
mod layouts;

use serde_json::{Value, json};

const PLATFORM: &str = "lumen-app-style-platform";
const LOCK: &str = "lumen-app-style.lock";

fn valid_patch(request: &Value) -> bool {
    let Some(fields) = request["changes"].as_object() else {
        return false;
    };
    !fields.is_empty()
        && fields.iter().all(|(key, value)| {
            let before = &request["before"][key];
            match key.as_str() {
                "main" | "secondary" => {
                    before.is_string()
                        && matches!(
                            value.as_str(),
                            Some("NoText" | "TextOnly" | "TextBesideIcon" | "TextUnderIcon")
                        )
                }
                "buttons" | "menus" => before.is_boolean() && value.is_boolean(),
                _ => false,
            }
        })
}

fn valid_fonts(request: &Value) -> bool {
    let Some(changes) = request["changes"].as_object() else {
        return false;
    };
    !changes.is_empty()
        && changes.iter().all(|(key, value)| {
            let known = matches!(
                key.as_str(),
                "font"
                    | "fixed"
                    | "smallestReadableFont"
                    | "toolBarFont"
                    | "menuFont"
                    | "activeFont"
            );
            let selection = match value {
                Value::Null => request["defaults"][key].is_string(),
                Value::String(font) => !font.is_empty() && !font.chars().any(char::is_control),
                _ => false,
            };
            known && selection && request["before"][key].is_string()
        })
}

fn valid_rendering(state: &Value) -> bool {
    let integer = |key: &str, max| state[key].as_u64().is_some_and(|n| n <= max);
    state.as_object().is_some_and(|obj| obj.len() == 6)
        && state["antiAliasing"].is_boolean()
        && state["exclude"].is_boolean()
        && integer("subPixel", 4)
        && integer("hinting", 3)
        && integer("excludeFrom", 9999)
        && integer("excludeTo", 9999)
        && (state["exclude"] == false
            || (state["excludeTo"] != 0
                && state["excludeFrom"].as_u64() <= state["excludeTo"].as_u64()))
}

fn valid_keyboard(request: &Value) -> bool {
    let Some(changes) = request["changes"].as_object() else {
        return false;
    };
    !changes.is_empty()
        && changes.iter().all(|(key, value)| {
            request["before"].get(key).is_some()
                && match key.as_str() {
                    "mode" => matches!(value.as_str(), Some("repeat" | "nothing")),
                    "delay" => value.as_u64().is_some_and(|n| (100..=5000).contains(&n)),
                    "rate" => value.as_f64().is_some_and(|n| (0.2..=200.0).contains(&n)),
                    "numLock" => value.as_u64().is_some_and(|n| n <= 2),
                    _ => false,
                }
        })
}

fn valid_frames(request: &Value) -> bool {
    let Some(patch) = request["changes"].as_object() else {
        return false;
    };
    !patch.is_empty()
        && patch.iter().all(|(key, value)| {
            let previous = &request["before"][key];
            match key.as_str() {
                "tips" | "closeOnMenu" => value.is_boolean() && previous.is_boolean(),
                "style" => {
                    value.as_object().is_some_and(|v| {
                        v.len() == 2
                            && ["library", "theme"].iter().all(|k| {
                                v[*k].as_str().is_some_and(|id| {
                                    !id.is_empty() && !id.chars().any(char::is_control)
                                })
                            })
                    }) && previous.is_object()
                }
                "buttons" => {
                    value.as_array().is_some_and(|v| {
                        v.len() == 2
                            && v.iter().all(|s| {
                                s.as_str().is_some_and(|s| {
                                    s.len() <= 128 && !s.chars().any(char::is_control)
                                })
                            })
                    }) && previous.is_array()
                }
                "border" => {
                    previous.is_string()
                        && matches!(
                            value.as_str(),
                            Some(
                                "Auto"
                                    | "None"
                                    | "NoSides"
                                    | "Tiny"
                                    | "Normal"
                                    | "Large"
                                    | "VeryLarge"
                                    | "Huge"
                                    | "VeryHuge"
                                    | "Oversized"
                            )
                        )
                }
                _ => false,
            }
        })
}

async fn preferences(op: &str) -> Result<Value, &'static str> {
    if matches!(
        op,
        "--toolbars" | "--fonts" | "--smoothing" | "--frames" | "--keyboard"
    ) {
        return theme_selection::platform(PLATFORM, &[op]).await;
    }
    let request = theme_selection::read_request()?;
    let valid = match op {
        "--set-keyboard" => valid_keyboard(&request),
        "--set-frames" => valid_frames(&request),
        "--set-fonts" => valid_fonts(&request),
        "--set-smoothing" => {
            valid_rendering(&request["before"]) && valid_rendering(&request["after"])
        }
        _ => valid_patch(&request),
    };
    if !valid {
        return Err("invalid");
    }
    let _lock = theme_selection::session_lock(LOCK)?;
    let reply = theme_selection::platform(PLATFORM, &[op, &request.to_string()]).await?;
    if op == "--set-smoothing" {
        // A new process reads what Fontconfig actually persisted, including size exclusions.
        let fresh = theme_selection::platform(PLATFORM, &["--smoothing"]).await?;
        let after = &request["after"];
        for (key, expected) in after.as_object().ok_or("invalid")? {
            if after["exclude"] == false && matches!(key.as_str(), "excludeFrom" | "excludeTo") {
                continue;
            }
            if fresh["values"][key] != *expected {
                return Err("write");
            }
        }
        return Ok(fresh);
    }
    Ok(reply)
}

#[tokio::main(flavor = "current_thread")]
async fn main() {
    let op = std::env::args().nth(1).unwrap_or_default();
    if matches!(
        op.as_str(),
        "--gtk-list" | "--gtk-preview" | "--gtk-apply" | "--gtk-install" | "--gtk-remove"
    ) {
        let reply = gtk::handle(&op)
            .await
            .unwrap_or_else(|error| json!({"error":error}));
        println!("{reply}");
        return;
    }
    if matches!(
        op.as_str(),
        "--keyboard-layouts" | "--set-layouts" | "--layout-live" | "--switch-layout"
    ) {
        let reply = layouts::handle(&op)
            .await
            .unwrap_or_else(|error| json!({"error":error}));
        println!("{reply}");
        return;
    }
    if matches!(
        op.as_str(),
        "--window-placements" | "--set-window-placement"
    ) {
        let result = placements::handle(&op)
            .await
            .unwrap_or_else(|error| json!({"error":error}));
        println!("{result}");
        return;
    }
    if matches!(
        op.as_str(),
        "--pick-window-class" | "--window-rules" | "--set-window-rule"
    ) {
        let result = rules::handle(&op)
            .await
            .unwrap_or_else(|error| json!({"error":error}));
        println!("{result}");
        return;
    }
    if matches!(
        op.as_str(),
        "--toolbars"
            | "--set-toolbars"
            | "--fonts"
            | "--set-fonts"
            | "--smoothing"
            | "--set-smoothing"
            | "--frames"
            | "--set-frames"
            | "--keyboard"
            | "--set-keyboard"
    ) {
        let reply = preferences(&op)
            .await
            .unwrap_or_else(|error| json!({ "error": error }));
        println!("{reply}");
    } else {
        theme_selection::serve(PLATFORM, LOCK).await;
    }
}

#[cfg(test)]
mod frame_tests {
    use super::*;

    #[test]
    fn keyboard_changes_accept_only_supported_values() {
        let before = json!({"mode":"accent","delay":600,"rate":25,"numLock":2});
        let valid = |changes: Value| valid_keyboard(&json!({"before":before,"changes":changes}));
        assert!(valid(
            json!({"delay":100,"rate":0.2,"numLock":0,"mode":"repeat"})
        ));
        assert!(valid(json!({"delay":5000,"rate":200,"mode":"nothing"})));
        for patch in [
            json!({}),
            json!({"rate":0}),
            json!({"delay":100.5}),
            json!({"numLock":3}),
            json!({"mode":"unknown"}),
            json!({"rate":"25"}),
            json!({"LayoutList":"us"}),
        ] {
            assert!(!valid(patch));
        }
    }

    #[test]
    fn accepts_only_named_frame_choices() {
        let state = json!({"border":"Auto","style":{"library":"org.kde.breeze","theme":"Breeze"}});
        for changes in [
            json!({"border":"Normal"}),
            json!({"style":{"library":"installed","theme":"one"}}),
        ] {
            assert!(valid_frames(&json!({"before":state,"changes":changes})));
        }
        for changes in [
            json!({"style":{"library":"only one"}}),
            json!({"border":"smallish"}),
            json!({"typo":true}),
            json!({}),
        ] {
            assert!(!valid_frames(&json!({"before":state,"changes":changes})));
        }
    }

    #[test]
    fn accepts_button_sides_as_one_change() {
        let before = json!({"buttons":["MS","IAX"],"tips":true});
        assert!(valid_frames(
            &json!({"before":before,"changes":{"buttons":["", "MSIAX"],"tips":false}})
        ));
        for changes in [
            json!({"buttons":["M"]}),
            json!({"buttons":[42,"X"]}),
            json!({"buttons":["M","X\n"]}),
            json!({"tips":"false"}),
        ] {
            assert!(!valid_frames(&json!({"before":before,"changes":changes})));
        }
    }
}
