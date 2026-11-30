#[path = "../theme_library.rs"]
mod theme_library;
#[path = "../theme_selection.rs"]
mod theme_selection;
use serde_json::json;
const HELPER: &str = "lumen-icon-platform";
const LOCK: &str = "lumen-icons.lock";

fn reserved(id: &str) -> bool {
    matches!(
        id,
        "default" | "hicolor" | "locolor" | "breeze" | "breeze-dark"
    )
}

#[tokio::main(flavor = "current_thread")]
async fn main() {
    let op = std::env::args().nth(1).unwrap_or_default();
    if matches!(op.as_str(), "--list" | "--install" | "--remove") {
        let result = theme_library::library(HELPER, LOCK, reserved, &op, || {
            theme_selection::platform(HELPER, &["--list"])
        })
        .await;
        println!("{}", result.unwrap_or_else(|error| json!({"error":error})));
    } else {
        theme_selection::serve(HELPER, LOCK).await;
    }
}
