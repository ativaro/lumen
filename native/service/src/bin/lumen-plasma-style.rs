//! Manage local Plasma styles independently of the active desktop selection.
#[path = "../theme_selection.rs"]
mod theme_selection;

#[path = "../theme_library.rs"]
mod theme_library;
use serde_json::{Value, json};
use std::env;
const HELPER: &str = "lumen-plasma-style-platform";
const LOCK: &str = "lumen-plasma-style.lock";
type Result<T> = std::result::Result<T, &'static str>;

fn reserved(id: &str) -> bool {
    id.starts_with("org.lumen.")
        || matches!(id, "default" | "LumenDock" | "LumenDark" | "LumenIslands")
}

// Appearance and its undo action already know the exact Lumen preset the user chose.
async fn apply_generated() -> Result<Value> {
    let request = theme_selection::read_request()?;
    let theme = request["theme"]
        .as_str()
        .filter(|s| s.starts_with("org.lumen.") && theme_library::valid_name(s))
        .ok_or("invalid")?;
    let previous = request["previous"].as_str().ok_or("invalid")?;
    let before = json!({"theme":previous,"locked":false});
    let _lock = theme_selection::session_lock(LOCK)?;
    theme_selection::platform(HELPER, &["--apply-generated", theme, &before.to_string()]).await
}

#[tokio::main(flavor = "current_thread")]
async fn main() {
    let op = env::args().nth(1).unwrap_or_default();
    let result = match op.as_str() {
        "--apply-generated" => apply_generated().await,
        "--list" | "--install" | "--remove" => {
            theme_library::library(HELPER, LOCK, reserved, &op, || {
                theme_selection::platform(HELPER, &["--list"])
            })
            .await
        }
        _ => return theme_selection::serve(HELPER, LOCK).await,
    };
    println!("{}", result.unwrap_or_else(|e| json!({"error":e})));
}
