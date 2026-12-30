//! Which languages `lumen-document blocks` reads a picture in: `LUMEN_OCR_LANGUAGES`, the list Tesseract takes.
//! Stand-ins for ImageMagick and Tesseract: the one writes the page, the other says what it was told.
use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::process::{Command, Stdio};

fn read(languages: Option<&str>) -> String {
    let dir = std::env::temp_dir().join(format!(
        "lumen-languages-test-{}-{}",
        std::process::id(),
        languages.unwrap_or("none")
    ));
    fs::create_dir_all(&dir).unwrap();
    for (name, script) in [
        ("convert", "for last; do :; done; : > \"${last#png:}\""),
        ("tesseract", "shift; printf '%s' \"$*\""),
    ] {
        let tool = dir.join(name);
        fs::write(&tool, format!("#!/bin/sh\n{script}\n")).unwrap();
        fs::set_permissions(&tool, fs::Permissions::from_mode(0o755)).unwrap();
    }
    let picture = dir.join("picture");
    fs::write(&picture, b"\x89PNG\r\n\x1a\n").unwrap();
    let mut command = Command::new(env!("CARGO_BIN_EXE_lumen-document"));
    command
        .args(["blocks", "image"])
        .arg(&dir)
        .env_clear()
        .env("PATH", &dir)
        .stdin(Stdio::from(fs::File::open(&picture).unwrap()));
    if let Some(languages) = languages {
        command.env("LUMEN_OCR_LANGUAGES", languages);
    }
    let output = command.output().unwrap();
    let _ = fs::remove_dir_all(&dir);
    String::from_utf8(output.stdout).unwrap()
}

#[test]
fn a_picture_is_read_in_the_languages_the_caller_names() {
    let line = read(Some("fra+deu+eng"));
    assert!(line.contains("-l fra+deu+eng --psm 3"), "{line}");
    // A caller that names none, as the agent's own reading on a computer, reads German and English.
    let line = read(None);
    assert!(line.contains("-l deu+eng --psm 3"), "{line}");
}
