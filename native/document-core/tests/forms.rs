//! Synthetic single-page forms through the same commands used by the server and desktop search.
use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::process::Command;

const PRINTED: &str = "BT /F1 12 Tf 10 275 Td (Name:) Tj 0 -40 Td (Name:) Tj ET";
const TEXT: &str =
    "<< /Subtype /Widget /FT /Tx /Rect [60 270 210 290] /T (f1_07) /TU (fallback) /V (Mia) >>";

fn stream(attrs: &str, content: &str) -> String {
    format!(
        "<< {attrs} /Length {} >>\nstream\n{content}\nendstream",
        content.len()
    )
}

// First extra object is 6. Keep field order independent of page order.
fn pdf(printed: &str, annots: &str, form: &str, extra: &[&str]) -> Vec<u8> {
    pdf_page(printed, annots, form, extra, "")
}

fn pdf_page(printed: &str, annots: &str, form: &str, extra: &[&str], page: &str) -> Vec<u8> {
    let mut objects = vec![
        format!("<< /Type /Catalog /Pages 2 0 R /AcroForm << {form} >> >>"),
        "<< /Type /Pages /Count 1 /Kids [3 0 R] >>".into(),
        format!(
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 300] {page} /Annots [{annots}] \
          /Resources << /Font << /F1 5 0 R >> /XObject << /Im 7 0 R >> >> /Contents 4 0 R >>"
        ),
        stream("", printed),
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>".into(),
    ];
    objects.extend(extra.iter().map(|s| s.to_string()));
    let mut file = "%PDF-1.7\n".to_string();
    let mut xref = format!("xref\n0 {}\n0000000000 65535 f \n", objects.len() + 1);
    for (i, obj) in objects.iter().enumerate() {
        xref += &format!("{:010} 00000 n \n", file.len());
        file += &format!("{} 0 obj\n{obj}\nendobj\n", i + 1);
    }
    file += &format!(
        "{xref}trailer\n<< /Size {} /Root 1 0 R >>\nstartxref\n{}\n%%EOF\n",
        objects.len() + 1,
        file.len()
    );
    file.into_bytes()
}

fn read(data: &[u8], mode: &str) -> String {
    let dir = std::env::temp_dir().join(format!(
        "forms-{}-{:?}",
        std::process::id(),
        std::thread::current().id()
    ));
    fs::create_dir_all(&dir).unwrap();
    let file = dir.join("form.pdf");
    fs::write(&file, data).unwrap();
    let ocr = dir.join("tesseract");
    fs::write(&ocr, "#!/bin/sh\necho 'Recognised scan'\n").unwrap();
    fs::set_permissions(&ocr, fs::Permissions::from_mode(0o700)).unwrap();
    let mut cmd = Command::new(env!("CARGO_BIN_EXE_lumen-document"));
    cmd.env_clear().env("PATH", &dir);
    if mode == "plan" {
        cmd.args(["pdf-cli", "text"]).arg(&file).arg("--ocr-plan");
    } else if mode == "text" {
        cmd.args(["pdf-cli", mode]).arg(&file);
    } else if mode == "pdf-words" {
        cmd.arg(mode).arg(&file).args(["0", "1"]);
    } else {
        cmd.args(["blocks", mode])
            .arg(&dir)
            .stdin(fs::File::open(&file).unwrap());
    }
    let result = cmd.output().unwrap();
    fs::remove_dir_all(dir).unwrap();
    let text = String::from_utf8(result.stdout)
        .unwrap()
        .replace("\\n", "\n");
    assert!(result.status.success(), "{text} {:?}", result.stderr);
    text
}

const HEADING: &str = "Form fields (names come from the PDF and may not appear on the page)";

fn entries(text: &str) -> Vec<&str> {
    let section = text.split_once(HEADING).unwrap().1;
    section.split('"').next().unwrap().trim().lines().collect()
}

fn form(printed: &str, widgets: &[&str]) -> Vec<u8> {
    let refs = (6..6 + widgets.len())
        .map(|n| format!("{n} 0 R "))
        .collect::<String>();
    pdf(printed, &refs, &format!("/Fields [{refs}]"), widgets)
}

#[test]
fn entries_use_pdf_names_and_annotation_order_even_beside_printed_labels() {
    let other = "<< /Subtype /Widget /FT /Tx /Rect [60 230 210 250] /T (f1_08) /V (Eva) >>";
    let data = form(PRINTED, &[other, TEXT]);
    let text = read(&data, "pdf");
    assert!(
        text.contains("Name:\nName:\n\nForm fields")
            && entries(&text) == ["[f1_08: Eva]", "[fallback: Mia]"],
        "{text}"
    );
    assert_eq!(text.matches(HEADING).count(), 1);
    let words = read(&data, "pdf-words");
    assert!(words.contains("Name:") && !words.contains("Mia"));
}

#[test]
fn desktop_search_gets_the_same_section() {
    let text = read(&form(PRINTED, &[TEXT]), "text");
    assert!(text.starts_with("Name:\nName:\n\nForm fields"));
    assert_eq!(entries(&text), ["[fallback: Mia]"]);
}

#[test]
fn inherited_comb_value_and_repeated_widgets_preserve_unicode() {
    let data = pdf(
        "BT /F1 12 Tf 10 275 Td (Form) Tj ET",
        "7 0 R 8 0 R",
        "/Fields [6 0 R]",
        &[
            "<< /FT /Tx /Ff 16777216 /MaxLen 5 /T (f2) /TU (Code) /V <FEFF004D00FC0142006C0065> /Kids [7 0 R 8 0 R] >>",
            "<< /Subtype /Widget /Parent 6 0 R /Rect [20 20 200 40] >>",
            "<< /Subtype /Widget /Parent 6 0 R /Rect [20 70 200 90] >>",
        ],
    );
    let text = read(&data, "pdf");
    assert_eq!(text.matches("Code: Müłle").count(), 2, "{text}");
}

#[test]
fn radio_options_come_from_the_pdf_and_checkbox_uses_the_visible_state() {
    let data = pdf(
        "BT /F1 12 Tf 40 205 Td (Post) Tj 100 0 Td (Mail) Tj -100 -40 Td (Copy) Tj ET",
        "8 0 R 9 0 R 7 0 R",
        "/Fields [6 0 R 9 0 R]",
        &[
            "<< /FT /Btn /Ff 32768 /T (f1) /V /B /Kids [7 0 R 8 0 R] >>",
            "<< /Subtype /Widget /Parent 6 0 R /Rect [20 200 35 215] /AP << /N << /Off 10 0 R /A 11 0 R >> >> >>",
            "<< /Subtype /Widget /Parent 6 0 R /Rect [120 200 135 215] /AP << /N << /Off 10 0 R /B 11 0 R >> >> >>",
            "<< /Subtype /Widget /FT /Btn /Rect [20 160 35 175] /T (f2) /AS /Off /V /Yes /AP << /N << /Off 10 0 R /Yes 11 0 R >> >> >>",
            &stream("/Subtype /Form /BBox [0 0 15 15]", ""),
            &stream("/Subtype /Form /BBox [0 0 15 15]", "2 2 10 10 re f"),
        ],
    );
    let text = read(&data, "pdf");
    assert!(
        entries(&text) == ["[f1 (B): [x]]", "[f2: [ ]]", "[f1 (A): [ ]]"],
        "{text}"
    );
}

#[test]
fn field_only_pages_still_run_ocr_without_password_appearances() {
    let data = pdf(
        "",
        "7 0 R 8 0 R 9 0 R",
        "/Fields [6 0 R 8 0 R 9 0 R]",
        &[
            "<< /FT /Tx /T (Password) /Ff 8192 /V (secret) /Kids [7 0 R] >>",
            "<< /Subtype /Widget /Parent 6 0 R /Rect [20 210 200 230] /AP << /N 10 0 R >> >>",
            "<< /Subtype /Widget /FT /Tx /Rect [20 110 200 130] /T (City) /V (Z\\374rich) >>",
            "<< /Subtype /Widget /FT /Tx /Rect [20 10 200 30] /T (Country) >>",
            &stream(
                "/Subtype /Form /BBox [0 0 180 20] /Resources << /Font << /F1 5 0 R >> >>",
                "BT /F1 10 Tf (secret) Tj ET",
            ),
        ],
    );
    let text = read(&data, "pdf");
    assert!(
        text.contains("Page 1\nRecognised scan\n\nForm fields")
            && entries(&text) == ["[City: Zürich]", "[Country: empty]"],
        "{text}"
    );
    assert!(
        text.contains("\"method\": \"ocr\"")
            && !text.contains("secret")
            && !text.contains("Password")
    );
}

#[test]
fn displayed_text_comes_first_and_the_different_stored_value_is_named() {
    let data = pdf(
        PRINTED,
        "6 0 R",
        "/Fields [6 0 R]",
        &[
            "<< /Subtype /Widget /FT /Tx /Rect [60 270 210 290] /V (old) /AP << /N 7 0 R >> >>",
            &stream(
                "/Subtype /Form /BBox [0 0 150 20] /Resources << /Font << /F1 5 0 R >> >>",
                "BT /F1 10 Tf 2 5 Td (new) Tj ET",
            ),
        ],
    );
    let text = read(&data, "pdf");
    assert!(entries(&text)[0] == "[new (stored: old)]", "{text}");
}

#[test]
fn choices_use_display_labels_and_values_stay_on_one_line() {
    let text = read(
        &form(
            "",
            &[
                "<< /Subtype /Widget /FT /Ch /Rect [10 100 210 120] /T (Cities) /Ff 2097152 /Opt [[(A) (Basel)] [(B) (Bern)]] /V [(A) (B)] >>",
                "<< /Subtype /Widget /FT /Tx /Rect [10 60 210 80] /T (Note) /V (one\\rtwo\\000) >>",
            ],
        ),
        "pdf",
    );
    assert!(
        entries(&text) == ["[Cities: Basel, Bern]", "[Note: one two]"],
        "{text}"
    );
}

#[test]
fn pure_xfa_names_the_gap_but_a_hybrid_uses_its_widgets() {
    let pure = read(
        &pdf(
            PRINTED,
            "",
            "/XFA 6 0 R /Fields []",
            &[&stream("", "<xfa/>")],
        ),
        "pdf",
    );
    assert!(
        pure.contains("Lumen cannot read the fields in this XFA form."),
        "{pure}"
    );
    let hybrid = read(
        &pdf(
            PRINTED,
            "6 0 R",
            "/XFA 7 0 R /Fields [6 0 R]",
            &[TEXT, &stream("", "<xfa/>")],
        ),
        "pdf",
    );
    assert!(entries(&hybrid)[0] == "[fallback: Mia]" && !hybrid.contains("XFA"));
}

#[test]
fn scan_and_fields_are_both_read_even_without_appearance_streams() {
    let data = pdf(
        "q 300 0 0 300 0 0 cm /Im Do Q",
        "6 0 R",
        "/Fields [6 0 R]",
        &[
            TEXT,
            &stream(
                "/Type /XObject /Subtype /Image /Width 1 /Height 1 /ColorSpace /DeviceGray /BitsPerComponent 8",
                "0",
            ),
        ],
    );
    let text = read(&data, "pdf");
    assert!(
        text.contains("Recognised scan\n\nForm fields")
            && entries(&text) == ["[fallback: Mia]"]
            && text.contains("\"method\": \"ocr\""),
        "{text}"
    );
}

#[test]
fn a_bad_parent_chain_does_not_hide_a_good_neighbour_or_disclose_a_password() {
    let broken = "<< /Subtype /Widget /FT /Tx /Parent 6 0 R /Rect [60 40 210 60] /V (secret) >>";
    let mut parents = (6..206)
        .map(|n| format!("<< /Parent {} 0 R >>", n + 1))
        .collect::<Vec<_>>();
    parents.push("<< /Ff 8192 >>".into());
    for tail in ["<< /Parent 6 0 R >>", "<< /Ff 8192 >>"] {
        *parents.last_mut().unwrap() = tail.into();
        let data = pdf(
            PRINTED,
            &format!("{broken} {TEXT} 42"),
            "",
            &parents.iter().map(String::as_str).collect::<Vec<_>>(),
        );
        let text = read(&data, "pdf");
        assert!(
            entries(&text)[0] == "[fallback: Mia]" && !text.contains("secret"),
            "{text}"
        );
    }
}

#[test]
fn oversized_annotation_lists_do_not_expand_their_references() {
    let text = read(
        &pdf(
            PRINTED,
            &"6 0 R ".repeat(100_000),
            "/Fields [6 0 R]",
            &[TEXT],
        ),
        "pdf",
    );
    assert!(
        text.contains("Name:\nName:") && text.contains("Too many annotations"),
        "{text}"
    );
}

#[test]
fn a_hidden_appearance_word_does_not_contradict_the_field() {
    let data = pdf(
        PRINTED,
        "6 0 R",
        "/Fields [6 0 R]",
        &[
            "<< /Subtype /Widget /FT /Tx /Rect [60 270 210 290] /V (Mia) /AP << /N 7 0 R >> >>",
            &stream(
                "/Subtype /Form /BBox [0 0 150 20]",
                "BT /F1 10 Tf 3 Tr (hidden) Tj ET",
            ),
        ],
    );
    let text = read(&data, "pdf");
    assert!(
        entries(&text)[0] == "[Mia]" && !text.contains("hidden"),
        "{text}"
    );
}

#[test]
fn missing_radio_appearances_do_not_select_every_member() {
    let text = read(
        &pdf(
            "",
            "7 0 R 8 0 R",
            "/Fields [6 0 R]",
            &[
                "<< /FT /Btn /Ff 32768 /T (Delivery) /V /1 /Opt [(Post) (Mail)] /Kids [7 0 R 8 0 R] >>",
                "<< /Subtype /Widget /Parent 6 0 R /Rect [20 200 35 215] >>",
                "<< /Subtype /Widget /Parent 6 0 R /Rect [20 150 35 165] >>",
            ],
        ),
        "pdf",
    );
    assert!(
        entries(&text) == ["[Delivery (Post): [ ]]", "[Delivery (Mail): [x]]"],
        "{text}"
    );
}

#[test]
fn a_damaged_child_cannot_unmask_its_parent_or_invalidate_other_fields() {
    let text = read(
        &pdf(
            PRINTED,
            "7 0 R 8 0 R",
            "/Fields [6 0 R 8 0 R]",
            &[
                "<< /FT /Tx /Ff 8192 /T (Password) /V (secret) /Kids [7 0 R] >>",
                "<< /Subtype /Widget /Parent 6 0 R /Ff 0 /Rect [20 200 35 215] >>",
                TEXT,
            ],
        ),
        "pdf",
    );
    assert!(
        entries(&text)[0] == "[fallback: Mia]" && !text.contains("secret"),
        "{text}"
    );
}

#[test]
fn index_probe_reads_structure_only_and_distinguishes_scans_and_forms() {
    let scan = stream(
        "/Type /XObject /Subtype /Image /Width 1 /Height 1 /ColorSpace /DeviceGray /BitsPerComponent 8",
        "0",
    );
    for (data, expected) in [
        (
            pdf(
                "q 300 0 0 300 0 0 cm /Im Do Q",
                "6 0 R",
                "/Fields []",
                &["<< /Subtype /Link /Rect [1 2 3 4] >>", &scan],
            ),
            false,
        ),
        (form("/Widget /AcroForm", &[]), false),
        (form(PRINTED, &[TEXT]), true),
        (pdf("", "6 0 R", "", &[TEXT]), true),
        (pdf("", "", "/XFA 6 0 R", &[&stream("", "<xfa/>")]), true),
    ] {
        let response = read(&data, "pdf-forms");
        assert_eq!(
            response,
            format!("{{\"info\": {{\"fields\": {expected}}}}}\n")
        );
    }
}

#[test]
fn desktop_search_keeps_both_a_cached_scan_and_newly_read_field_values() {
    use sha2::{Digest, Sha256};
    use std::io::Write;
    use std::os::unix::fs::MetadataExt;
    use std::process::Stdio;
    let dir = std::env::temp_dir().join(format!("forms-cache-{}", std::process::id()));
    let docs = dir.join("documents");
    fs::create_dir_all(&docs).unwrap();
    let file = docs.join("form.pdf");
    fs::write(&file, form("", &[TEXT])).unwrap();
    let m = fs::metadata(&file).unwrap();
    let stamp = [
        m.dev() as i64,
        m.ino() as i64,
        m.size() as i64,
        m.mtime() * 1_000_000_000 + m.mtime_nsec(),
        m.ctime() * 1_000_000_000 + m.ctime_nsec(),
    ];
    let hash = Sha256::digest(file.as_os_str().as_encoded_bytes());
    let name = hash.iter().map(|b| format!("{b:02x}")).collect::<String>();
    fs::write(
        dir.join(name + ".json"),
        format!(r#"{{"stamp":{stamp:?},"ocr":"Application"}}"#),
    )
    .unwrap();
    let mut child = Command::new(env!("CARGO_BIN_EXE_lumen-document"))
        .arg("search")
        .env_clear()
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    write!(
        child.stdin.take().unwrap(),
        r#"{{"root":{docs:?},"cache":{dir:?},"visual":true,"groups":[["Application"],["Mia"]]}}"#
    )
    .unwrap();
    let text = String::from_utf8(child.wait_with_output().unwrap().stdout).unwrap();
    fs::remove_dir_all(dir).unwrap();
    assert!(
        text.contains("\"type\": \"hit\"")
            && text.contains("Application")
            && text.contains("fallback: Mia"),
        "{text}"
    );
}

#[test]
fn a_named_appearance_is_read_and_a_self_parent_is_skipped() {
    let data = pdf(
        PRINTED,
        "6 0 R 7 0 R",
        "/Fields [6 0 R 7 0 R]",
        &[
            "<< /Subtype /Widget /FT /Tx /Rect [60 270 210 290] /V (old) /AS /Now /AP << /N << /Now 8 0 R >> >> >>",
            "<< /Subtype /Widget /FT /Tx /Rect [60 230 210 250] /V (secret) /Parent 7 0 R >>",
            &stream(
                "/Subtype /Form /BBox [0 0 150 20]",
                "BT /F1 10 Tf 2 5 Td (current) Tj ET",
            ),
        ],
    );
    let text = read(&data, "pdf");
    assert!(
        entries(&text)[0] == "[current (stored: old)]" && !text.contains("secret"),
        "{text}"
    );
}

#[test]
fn reversed_corners_are_valid_and_the_crop_is_respected() {
    let data = pdf_page(
        PRINTED,
        "6 0 R 7 0 R 8 0 R",
        "",
        &[
            "<< /Subtype /Widget /FT /Tx /Rect [210 290 60 270] /V (Mia) >>",
            "<< /Subtype /Widget /FT /Tx /Rect [250 250 290 270] /V (INTERN) >>",
            "<< /Subtype /Widget /FT /Tx /Rect [310 260 350 280] /V (OUTSIDE) >>",
        ],
        "/CropBox [0 0 230 300]",
    );
    let text = read(&data, "text");
    assert!(
        text.contains("[Mia]") && !text.contains("INTERN") && !text.contains("OUTSIDE"),
        "{text}"
    );
}

#[test]
fn need_appearances_uses_the_value_instead_of_stale_ink() {
    let data = pdf(
        PRINTED,
        "6 0 R",
        "/NeedAppearances true /Fields [6 0 R]",
        &[
            "<< /Subtype /Widget /FT /Tx /Rect [60 270 210 290] /TU (Wohnort) /V (Hamburg) /AP << /N 7 0 R >> >>",
            &stream(
                "/Subtype /Form /BBox [0 0 150 20]",
                "BT /F1 10 Tf 2 5 Td (Berlin) Tj ET",
            ),
        ],
    );
    let text = read(&data, "text");
    assert!(
        text.contains("[Wohnort: Hamburg]") && !text.contains("Berlin"),
        "{text}"
    );
}

#[test]
fn need_appearances_keeps_the_drawn_state_unless_the_value_names_one() {
    let data = pdf(
        PRINTED,
        "6 0 R 7 0 R 8 0 R 9 0 R 11 0 R 12 0 R",
        "/NeedAppearances true /Fields [6 0 R 7 0 R 8 0 R 9 0 R 10 0 R]",
        &[
            "<< /Subtype /Widget /FT /Btn /Rect [20 200 35 215] /T (text) /AS /Yes /V (Yes) >>",
            "<< /Subtype /Widget /FT /Btn /Rect [20 180 35 195] /T (none) /AS /Yes >>",
            "<< /Subtype /Widget /FT /Btn /Rect [20 160 35 175] /T (stale on) /AS /Yes /V /Off >>",
            "<< /Subtype /Widget /FT /Btn /Rect [20 140 35 155] /T (stale off) /AS /Off /V /Yes >>",
            "<< /FT /Btn /Ff 32768 /T (radio) /V (Ja) /Kids [11 0 R 12 0 R] >>",
            "<< /Subtype /Widget /Parent 10 0 R /Rect [20 120 35 135] /AS /Ja >>",
            "<< /Subtype /Widget /Parent 10 0 R /Rect [40 120 55 135] /AS /Off >>",
        ],
    );
    let text = read(&data, "text");
    assert_eq!(
        entries(&text),
        [
            "[text: [x]]",
            "[none: [x]]",
            "[stale on: [ ]]",
            "[stale off: [x]]",
            "[radio: [x]]",
            "[radio: [ ]]"
        ]
    );
}

#[test]
fn a_group_tooltip_does_not_replace_the_names_of_its_fields() {
    let data = pdf(
        PRINTED,
        "7 0 R 8 0 R 10 0 R",
        "/Fields [6 0 R]",
        &[
            "<< /T (person) /TU (Applicant) /Kids [7 0 R 8 0 R 9 0 R] >>",
            "<< /Subtype /Widget /Parent 6 0 R /FT /Tx /Rect [20 200 200 215] /T (first) /V (Mia) >>",
            "<< /Subtype /Widget /Parent 6 0 R /FT /Tx /Rect [20 180 200 195] /T (f2) /TU (Family name) /V (Weber) >>",
            "<< /Parent 6 0 R /FT /Tx /T (born) /V (1990) /Kids [10 0 R] >>",
            "<< /Subtype /Widget /Parent 9 0 R /Rect [20 160 200 175] >>",
        ],
    );
    let text = read(&data, "text");
    assert_eq!(
        entries(&text),
        ["[first: Mia]", "[Family name: Weber]", "[born: 1990]"]
    );
}

#[test]
fn a_partial_scan_beside_an_empty_signature_is_not_blank() {
    let picture = stream(
        "/Type /XObject /Subtype /Image /Width 1 /Height 1 /ColorSpace /DeviceGray /BitsPerComponent 8",
        "0",
    );
    let image = "q 230 0 0 140 0 0 cm /Im Do Q";
    let data = pdf(
        image,
        "6 0 R",
        "",
        &[
            "<< /Subtype /Widget /FT /Sig /Rect [20 80 200 90] /T (Signature1) >>",
            &picture,
        ],
    );
    let text = read(&data, "pdf");
    assert!(
        text.contains("Recognised scan") && text.contains("Signature1: empty"),
        "{text}"
    );
    assert!(read(&data, "plan").contains("\"ocr\":[0]"));
}

#[test]
fn desktop_short_header_and_check_do_not_hide_a_partial_scan() {
    let data = pdf(
        "BT /F1 12 Tf 10 275 Td (Seite 1) Tj ET q 220 0 0 150 0 0 cm /Im Do Q",
        "6 0 R",
        "",
        &[
            "<< /Subtype /Widget /FT /Btn /Rect [20 80 35 95] /T (Box) /V /On >>",
            &stream(
                "/Type /XObject /Subtype /Image /Width 1 /Height 1 /ColorSpace /DeviceGray /BitsPerComponent 8",
                "0",
            ),
        ],
    );
    assert!(read(&data, "plan").contains("\"ocr\":[0]"));
}

#[test]
fn recognition_draws_all_widgets_with_complete_non_password_chains() {
    let look = stream("/Subtype /Form /BBox [0 0 10 10]", "0 g 0 0 10 10 re f");
    let mut widgets = vec![
        look,
        "<< /FT /Sig >>".into(),
        "<< /FT /Tx /Ff 8192 >>".into(),
        "<< /Parent 9 0 R >>".into(),
    ];
    let mut refs = String::new();
    for (i, attrs) in [
        "/Parent 7 0 R",
        "/FT /Btn /Ff 65536",
        "/FT /Tx",
        "/FT /Ch",
        "/FT /Btn /V /On",
        "/FT /Sig /Parent 8 0 R",
        "/FT /Sig /Parent 9 0 R",
        "/FT /Sig /Parent 999 0 R",
        "/FT /Sig /Ff (bad)",
        "/FT /Other",
    ]
    .iter()
    .enumerate()
    {
        let x = 10 + i * 25;
        refs += &format!("{} 0 R ", widgets.len() + 6);
        widgets.push(format!(
            "<< /Subtype /Widget {attrs} /Rect [{x} 100 {} 110] /AP << /N 6 0 R >> >>",
            x + 10
        ));
    }
    let data = pdf(
        "",
        &refs,
        "",
        &widgets.iter().map(String::as_str).collect::<Vec<_>>(),
    );
    let doc = lumen_document::pdf::Document::new(data).unwrap();
    let picture = lumen_document::render::for_ocr(&doc, 0, 1.).unwrap();
    let drawn: Vec<_> = (0..10)
        .filter(|i| picture.pixel(15 + i * 25, 195).unwrap().red() == 0)
        .collect();
    assert_eq!(drawn, [0, 1, 2, 3, 4]);
}

#[test]
fn kids_without_a_backlink_can_still_have_a_public_value() {
    let data = pdf(
        PRINTED,
        "7 0 R",
        "/Fields [6 0 R]",
        &[
            "<< /FT /Tx /Kids [7 0 R] >>",
            "<< /Subtype /Widget /FT /Tx /T (w) /Rect [20 100 30 110] /V (public) /AP << /N 8 0 R >> >>",
            &stream("/Subtype /Form /BBox [0 0 10 10]", "0 g 0 0 10 10 re f"),
        ],
    );
    assert!(read(&data, "text").contains("public"));
    let doc = lumen_document::pdf::Document::new(data).unwrap();
    assert_eq!(
        lumen_document::render::for_ocr(&doc, 0, 1.)
            .unwrap()
            .pixel(25, 195)
            .unwrap()
            .red(),
        0
    );
}

#[test]
fn kids_of_a_password_field_stay_private_despite_a_foreign_parent() {
    let data = pdf(
        PRINTED,
        "7 0 R 10 0 R",
        "/Fields [6 0 R 8 0 R]",
        &[
            "<< /FT /Tx /Ff 8192 /Kids [7 0 R] >>",
            "<< /Subtype /Widget /FT /Tx /Parent 8 0 R /Rect [20 100 30 110] /V (secret) /AP << /N 9 0 R >> >>",
            "<< /FT /Tx /T (public) /Kids [7 0 R] >>",
            &stream("/Subtype /Form /BBox [0 0 10 10]", "0 g 0 0 10 10 re f"),
            "<< /Subtype /Widget /Parent 7 0 R /Rect [40 100 50 110] /V (also-private) /AP << /N 9 0 R >> >>",
        ],
    );
    let text = read(&data, "text");
    assert!(
        !text.contains("secret") && !text.contains("also-private"),
        "{text}"
    );
    let doc = lumen_document::pdf::Document::new(data).unwrap();
    let image = lumen_document::render::for_ocr(&doc, 0, 1.).unwrap();
    for x in [25, 45] {
        assert_eq!(image.pixel(x, 195).unwrap().red(), 255);
    }
}

#[test]
fn a_missing_backlink_to_a_password_field_cannot_expose_text_or_ink() {
    let data = pdf(
        PRINTED,
        "7 0 R 8 0 R",
        "/Fields [6 0 R 8 0 R]",
        &[
            "<< /FT /Tx /Ff 8192 /Kids [7 0 R] >>",
            "<< /Subtype /Widget /FT /Tx /Rect [20 100 30 110] /V (secret) /AP << /N 9 0 R >> >>",
            TEXT,
            &stream("/Subtype /Form /BBox [0 0 10 10]", "0 g 0 0 10 10 re f"),
        ],
    );
    let text = read(&data, "text");
    assert!(!text.contains("secret") && text.contains("Mia"), "{text}");
    let doc = lumen_document::pdf::Document::new(data).unwrap();
    let picture = lumen_document::render::for_ocr(&doc, 0, 1.).unwrap();
    assert_eq!(picture.pixel(25, 195).unwrap().red(), 255);
}

#[test]
fn broken_annotations_do_not_suppress_scan_or_field_text() {
    let data = pdf("", "99 0 R 42 6 0 R", "", &[TEXT]);
    let text = read(&data, "pdf");
    assert!(
        text.contains("Recognised scan") && text.contains("[fallback: Mia]"),
        "{text}"
    );
}

#[test]
fn repeated_values_share_the_page_limit() {
    for size in [260_000, 500_000 - HEADING.len() - 12] {
        let data = pdf(
            PRINTED,
            "6 0 R 7 0 R",
            "/Fields [6 0 R 7 0 R]",
            &[
                "<< /Subtype /Widget /FT /Tx /Rect [20 100 30 110] /T (first) /V 8 0 R >>",
                "<< /Subtype /Widget /FT /Tx /Rect [20 60 30 70] /T (second) /V 8 0 R >>",
                &format!("({})", "A".repeat(size)),
            ],
        );
        let text = read(&data, "text");
        let section = &text[text.find(HEADING).unwrap()..];
        assert!(section.len() <= 500_000);
        assert!(section.contains("Some form fields exceed the page limit."));
        assert!(!section.contains("[second: "));
        if size == 260_000 {
            assert!(section.contains("[first: "));
        }
    }
}

#[test]
fn an_empty_widget_name_does_not_hide_the_field_tooltip() {
    let data = pdf(
        PRINTED,
        "7 0 R 8 0 R",
        "/Fields [6 0 R]",
        &[
            "<< /FT /Tx /T (born) /TU (Date of birth) /V (1990) /Kids [7 0 R 8 0 R] >>",
            "<< /Subtype /Widget /Parent 6 0 R /T () /Rect [20 200 200 215] >>",
            "<< /Subtype /Widget /Parent 6 0 R /T null /Rect [20 180 200 195] >>",
        ],
    );
    let text = read(&data, "text");
    assert_eq!(text.matches("[Date of birth: 1990]").count(), 2, "{text}");
}

#[test]
fn grouped_checkboxes_name_their_own_on_states() {
    let data = pdf(
        PRINTED,
        "7 0 R 8 0 R",
        "/Fields [6 0 R]",
        &[
            "<< /FT /Btn /T (Transport) /V /Train /Kids [7 0 R 8 0 R] >>",
            "<< /Subtype /Widget /Parent 6 0 R /Rect [20 200 35 215] /AP << /N << /Off 9 0 R /Bus 10 0 R >> >> >>",
            "<< /Subtype /Widget /Parent 6 0 R /Rect [20 160 35 175] /AP << /N << /Train 10 0 R >> >> >>",
            &stream("/Subtype /Form /BBox [0 0 15 15]", ""),
            &stream("/Subtype /Form /BBox [0 0 15 15]", "2 2 10 10 re f"),
        ],
    );
    let text = read(&data, "pdf");
    assert!(
        text.contains("[Transport (Train): [x]]") && text.contains("[Transport (Bus): [ ]]"),
        "{text}"
    );
}
