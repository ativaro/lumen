//! `lumen-document replace` and `create` end to end: the program is started, the files are built here and
//! read back.
//! No office suite is needed; the documents are small hand-written ZIP packages.
use std::fs;
use std::io::{Cursor, Read, Write};
use std::os::unix::fs::{MetadataExt, PermissionsExt};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicUsize, Ordering};
use zip::write::SimpleFileOptions;
use zip::{CompressionMethod, ZipArchive, ZipWriter};

const W: &str = "xmlns:w=\"http://schemas.openxmlformats.org/wordprocessingml/2006/main\"";
const OPEN: &str = "xmlns:office=\"urn:oasis:names:tc:opendocument:xmlns:office:1.0\" xmlns:text=\"urn:oasis:names:tc:opendocument:xmlns:text:1.0\" xmlns:table=\"urn:oasis:names:tc:opendocument:xmlns:table:1.0\" xmlns:draw=\"urn:oasis:names:tc:opendocument:xmlns:drawing:1.0\" xmlns:style=\"urn:oasis:names:tc:opendocument:xmlns:style:1.0\" xmlns:svg=\"urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0\" xmlns:dc=\"http://purl.org/dc/elements/1.1/\" xmlns:fo=\"urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0\"";
const OLD: &str = "Lindenweg 12";
const NEW: &str = "Am Mühlbach 7";
const MIME: &str = "application/vnd.oasis.opendocument.text";

// ---- files and the program ----

struct Dir(PathBuf);

impl Dir {
    fn new() -> Dir {
        static COUNT: AtomicUsize = AtomicUsize::new(0);
        let path = std::env::temp_dir().join(format!(
            "lumen-replace-test-{}-{}",
            std::process::id(),
            COUNT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir_all(&path).unwrap();
        Dir(path)
    }

    fn put(&self, name: &str, bytes: &[u8]) -> PathBuf {
        let path = self.0.join(name);
        fs::write(&path, bytes).unwrap();
        path
    }

    fn names(&self) -> Vec<String> {
        let mut names: Vec<String> = fs::read_dir(&self.0)
            .unwrap()
            .map(|e| e.unwrap().file_name().into_string().unwrap())
            .collect();
        names.sort();
        names
    }
}

impl Drop for Dir {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

struct Run {
    out: String,
    err: String,
    code: i32,
}

fn run(args: &[&str]) -> Run {
    let done = Command::new(env!("CARGO_BIN_EXE_lumen-document"))
        .args(args)
        .stdin(Stdio::null())
        .output()
        .unwrap();
    finished(done)
}

fn finished(done: std::process::Output) -> Run {
    Run {
        out: String::from_utf8_lossy(&done.stdout).into_owned(),
        err: String::from_utf8_lossy(&done.stderr).into_owned(),
        code: done.status.code().unwrap_or(-1),
    }
}

fn replace(files: &[&Path], search: &str, with: &str, flags: &[&str]) -> Run {
    let files: Vec<&str> = files.iter().map(|f| f.to_str().unwrap()).collect();
    let mut args = vec!["replace"];
    args.extend(files);
    args.extend(["--search", search, "--replace", with]);
    args.extend(flags);
    run(&args)
}

// ---- building packages ----

/// A ZIP package: name, bytes, and whether the entry is stored without compression.
fn package(parts: &[(&str, &[u8], bool)]) -> Vec<u8> {
    let mut writer = ZipWriter::new(Cursor::new(Vec::new()));
    for (name, bytes, stored) in parts {
        let method = if *stored {
            CompressionMethod::Stored
        } else {
            CompressionMethod::Deflated
        };
        writer
            .start_file(
                *name,
                SimpleFileOptions::default().compression_method(method),
            )
            .unwrap();
        writer.write_all(bytes).unwrap();
    }
    writer.finish().unwrap().into_inner()
}

const PICTURE: &[u8] = b"\x89PNG\r\n\x1a\n not really a picture, but bytes that must not change";

fn docx_with(body: &str, extra: &[(&str, String)]) -> Vec<u8> {
    let document = format!(
        "<?xml version=\"1.0\" encoding=\"UTF-8\"?><w:document {W}><w:body>{body}</w:body></w:document>"
    );
    let core = format!(
        "<cp:coreProperties xmlns:cp=\"c\" xmlns:dc=\"http://purl.org/dc/elements/1.1/\"><dc:title>{OLD}</dc:title></cp:coreProperties>"
    );
    let comments = format!(
        "<w:comments {W}><w:comment><w:p><w:r><w:t>{OLD}</w:t></w:r></w:p></w:comment></w:comments>"
    );
    let mut parts: Vec<(String, Vec<u8>)> = vec![
        ("[Content_Types].xml".into(), b"<Types/>".to_vec()),
        ("_rels/.rels".into(), b"<Relationships/>".to_vec()),
        ("word/document.xml".into(), document.into_bytes()),
        ("word/comments.xml".into(), comments.into_bytes()),
        ("docProps/core.xml".into(), core.into_bytes()),
        ("word/media/logo.png".into(), PICTURE.to_vec()),
    ];
    for (name, xml) in extra {
        parts.push((name.to_string(), xml.clone().into_bytes()));
    }
    let refs: Vec<(&str, &[u8], bool)> = parts
        .iter()
        .map(|(n, b)| (n.as_str(), b.as_slice(), false))
        .collect();
    package(&refs)
}

/// Without the picture, whose bytes are no real image: `blocks` would try to recognise text in it.
fn bare_docx(body: &str) -> Vec<u8> {
    let document = format!("<w:document {W}><w:body>{body}</w:body></w:document>");
    package(&[
        ("[Content_Types].xml", b"<Types/>", false),
        ("word/document.xml", document.as_bytes(), false),
    ])
}

fn bare_odt(content: &str) -> Vec<u8> {
    let content = format!(
        "<office:document-content {OPEN}><office:body><office:text>{content}</office:text></office:body></office:document-content>"
    );
    package(&[
        ("mimetype", MIME.as_bytes(), true),
        ("content.xml", content.as_bytes(), false),
    ])
}

fn docx(body: &str) -> Vec<u8> {
    docx_with(body, &[])
}

fn margin(root: &str, body: &str) -> String {
    format!("<w:{root} {W}>{body}</w:{root}>")
}

fn run_of(text: &str) -> String {
    format!("<w:r><w:t xml:space=\"preserve\">{text}</w:t></w:r>")
}

fn para(runs: &[String]) -> String {
    format!("<w:p>{}</w:p>", runs.concat())
}

fn odt_with(content: &str, styles: &str, extra: &[(&str, &str)]) -> Vec<u8> {
    let content = format!(
        "<?xml version=\"1.0\" encoding=\"UTF-8\"?><office:document-content {OPEN}><office:body><office:text>{content}</office:text></office:body></office:document-content>"
    );
    let styles = format!(
        "<office:document-styles {OPEN}><office:master-styles><style:master-page style:name=\"Standard\">{styles}</style:master-page></office:master-styles></office:document-styles>"
    );
    let meta = format!(
        "<office:document-meta {OPEN}><office:meta><dc:title>{OLD}</dc:title></office:meta></office:document-meta>"
    );
    let manifest = "<manifest:manifest xmlns:manifest=\"urn:oasis:names:tc:opendocument:xmlns:manifest:1.0\"/>";
    let mut parts: Vec<(&str, &[u8], bool)> = vec![
        ("mimetype", MIME.as_bytes(), true),
        ("content.xml", content.as_bytes(), false),
        ("styles.xml", styles.as_bytes(), false),
        ("meta.xml", meta.as_bytes(), false),
        ("Pictures/logo.png", PICTURE, false),
        ("META-INF/manifest.xml", manifest.as_bytes(), false),
    ];
    for (name, xml) in extra {
        parts.push((name, xml.as_bytes(), false));
    }
    package(&parts)
}

fn odt(content: &str) -> Vec<u8> {
    odt_with(content, "", &[])
}

// ---- reading packages back ----

fn entries(bytes: &[u8]) -> Vec<(String, CompressionMethod, Vec<u8>)> {
    let mut archive = ZipArchive::new(Cursor::new(bytes)).unwrap();
    (0..archive.len())
        .map(|i| {
            let mut entry = archive.by_index(i).unwrap();
            let mut data = Vec::new();
            entry.read_to_end(&mut data).unwrap();
            (
                entry.name().unwrap().into_owned(),
                entry.compression(),
                data,
            )
        })
        .collect()
}

fn part(path: &Path, name: &str) -> String {
    let all = entries(&fs::read(path).unwrap());
    let (_, _, data) = all
        .iter()
        .find(|(n, _, _)| n == name)
        .unwrap_or_else(|| panic!("{name} missing"));
    String::from_utf8(data.clone()).unwrap()
}

/// The same package before and after: only these parts may differ, everything else byte for byte,
/// with the same names in the same order and the same compression.
fn only_changed(before: &[u8], after: &[u8], changed: &[&str]) {
    let (b, a) = (entries(before), entries(after));
    assert_eq!(
        b.iter().map(|e| (&e.0, e.1)).collect::<Vec<_>>(),
        a.iter().map(|e| (&e.0, e.1)).collect::<Vec<_>>(),
        "names, order and compression"
    );
    for (old, new) in b.iter().zip(&a) {
        if changed.contains(&old.0.as_str()) {
            assert_ne!(old.2, new.2, "{} should have changed", old.0);
        } else {
            assert_eq!(old.2, new.2, "{} must stay as it was", old.0);
        }
    }
}

fn line(done: &Run, path: &Path) -> String {
    let prefix = format!("{}: ", path.display());
    done.out
        .lines()
        .find_map(|l| l.strip_prefix(&prefix).map(String::from))
        .unwrap_or_else(|| panic!("no line for {}: {}", path.display(), done.out))
}

// ---- the commands ----

#[test]
fn one_run_is_replaced_and_the_line_carries_the_proof() {
    let dir = Dir::new();
    let before = docx(&format!(
        "{}{}",
        para(&[run_of("Absender")]),
        para(&[run_of(OLD)])
    ));
    let file = dir.put("brief.docx", &before);
    let done = replace(&[&file], OLD, NEW, &[]);
    assert_eq!(done.code, 0, "{}{}", done.out, done.err);
    assert_eq!(line(&done, &file), "vorher=1 ersetzt=1 danach=0");
    assert!(
        done.out
            .lines()
            .last()
            .unwrap()
            .starts_with("Summe: Dateien=1 vorher=1 ersetzt=1 danach=0"),
        "{}",
        done.out
    );
    let xml = part(&file, "word/document.xml");
    assert!(
        xml.contains(&format!("<w:t xml:space=\"preserve\">{NEW}</w:t>")) && !xml.contains(OLD),
        "{xml}"
    );
    only_changed(&before, &fs::read(&file).unwrap(), &["word/document.xml"]);
}

#[test]
fn a_search_spread_over_three_runs_with_different_formatting_keeps_the_first_runs_formatting() {
    let dir = Dir::new();
    let runs = [
        "<w:r><w:rPr><w:b/></w:rPr><w:t>Linden</w:t></w:r>".to_string(),
        "<w:r><w:rPr><w:i/></w:rPr><w:t xml:space=\"preserve\">weg </w:t></w:r>".to_string(),
        "<w:r><w:rPr><w:u w:val=\"single\"/></w:rPr><w:t>12</w:t></w:r>".to_string(),
    ];
    let before = docx(&para(&runs));
    let file = dir.put("a.docx", &before);
    let done = replace(&[&file], OLD, NEW, &[]);
    assert_eq!(
        line(&done, &file),
        "vorher=1 ersetzt=1 danach=0",
        "{}",
        done.out
    );
    assert_eq!(
        part(&file, "word/document.xml")
            .split("<w:body>")
            .nth(1)
            .unwrap()
            .split("</w:body>")
            .next()
            .unwrap(),
        "<w:p><w:r><w:rPr><w:b/></w:rPr><w:t>Am Mühlbach 7</w:t></w:r>\
         <w:r><w:rPr><w:i/></w:rPr><w:t xml:space=\"preserve\"></w:t></w:r>\
         <w:r><w:rPr><w:u w:val=\"single\"/></w:rPr><w:t></w:t></w:r></w:p>"
    );
}

#[test]
fn street_and_town_in_their_own_paragraphs_of_three_runs() {
    let dir = Dir::new();
    let split = |a: &str, b: &str, c: &str| {
        para(&[
            run_of(a),
            format!("<w:r><w:rPr><w:b/></w:rPr><w:t>{b}</w:t></w:r>"),
            run_of(c),
        ])
    };
    let body = format!(
        "{}{}{}",
        split("Erika ", "Bei", "spiel"),
        split("Linden", "weg ", "12"),
        split("00815 ", "Birken", "furt")
    );
    let file = dir.put("heizkosten.docx", &docx(&body));
    let street = replace(&[&file], OLD, NEW, &["--whole-paragraph"]);
    assert_eq!(
        line(&street, &file),
        "vorher=1 ersetzt=1 danach=0",
        "{}",
        street.out
    );
    let town = replace(
        &[&file],
        "00815 Birkenfurt",
        "00917 Krähenfurt",
        &["--whole-paragraph"],
    );
    assert_eq!(
        line(&town, &file),
        "vorher=1 ersetzt=1 danach=0",
        "{}",
        town.out
    );
    let xml = part(&file, "word/document.xml");
    assert!(
        xml.contains(">Am Mühlbach 7</w:t>") && xml.contains(">00917 Krähenfurt</w:t>"),
        "{xml}"
    );
    assert!(
        xml.contains("Bei") && xml.contains("spiel"),
        "other paragraphs stay: {xml}"
    );
    assert!(!xml.contains("Linden") && !xml.contains("Birken"), "{xml}");
}

#[test]
fn header_footer_table_cell_and_footnote_are_searched_too() {
    let dir = Dir::new();
    let body = format!(
        "<w:tbl><w:tr><w:tc>{}</w:tc><w:tc>{}</w:tc></w:tr></w:tbl>",
        para(&[run_of("Anschrift")]),
        para(&[run_of(OLD)])
    );
    let before = docx_with(
        &body,
        &[
            (
                "word/header1.xml",
                margin("hdr", &para(&[run_of(&format!("Erika · {OLD} · 00815"))])),
            ),
            ("word/footer2.xml", margin("ftr", &para(&[run_of(OLD)]))),
            (
                "word/footnotes.xml",
                margin(
                    "footnotes",
                    &format!(
                        "<w:footnote>{}</w:footnote>",
                        para(&[run_of(&format!("siehe {OLD}"))])
                    ),
                ),
            ),
            (
                "word/endnotes.xml",
                margin(
                    "endnotes",
                    &format!("<w:endnote>{}</w:endnote>", para(&[run_of(OLD)])),
                ),
            ),
        ],
    );
    let file = dir.put("a.docx", &before);
    let counted = replace(&[&file], OLD, NEW, &["--count-only"]);
    assert_eq!(line(&counted, &file), "vorher=5", "{}", counted.out);
    let done = replace(&[&file], OLD, NEW, &[]);
    assert_eq!(
        line(&done, &file),
        "vorher=5 ersetzt=5 danach=0",
        "{}",
        done.out
    );
    assert!(part(&file, "word/header1.xml").contains("Erika · Am Mühlbach 7 · 00815"));
    for name in [
        "word/footer2.xml",
        "word/footnotes.xml",
        "word/endnotes.xml",
        "word/document.xml",
    ] {
        let xml = part(&file, name);
        assert!(xml.contains(NEW) && !xml.contains(OLD), "{name}: {xml}");
    }
    only_changed(
        &before,
        &fs::read(&file).unwrap(),
        &[
            "word/document.xml",
            "word/header1.xml",
            "word/footer2.xml",
            "word/footnotes.xml",
            "word/endnotes.xml",
        ],
    );
}

#[test]
fn an_odt_changes_content_and_the_headers_in_styles_xml() {
    let dir = Dir::new();
    let before = odt_with(
        &format!(
            "<text:p>Absender</text:p><text:h text:outline-level=\"1\">{OLD}</text:h><table:table><table:table-row><table:table-cell><text:p>{OLD}</text:p></table:table-cell></table:table-row></table:table>"
        ),
        &format!(
            "<style:header><text:p>Erika, {OLD}</text:p></style:header><style:footer><text:p>{OLD}</text:p></style:footer>"
        ),
        &[],
    );
    let file = dir.put("a.odt", &before);
    let done = replace(&[&file], OLD, NEW, &[]);
    assert_eq!(
        line(&done, &file),
        "vorher=4 ersetzt=4 danach=0",
        "{}",
        done.out
    );
    assert_eq!(part(&file, "styles.xml").matches(NEW).count(), 2);
    assert_eq!(part(&file, "content.xml").matches(NEW).count(), 2);
    only_changed(
        &before,
        &fs::read(&file).unwrap(),
        &["content.xml", "styles.xml"],
    );
}

#[test]
fn an_odt_search_over_spans_tabs_and_runs_of_spaces() {
    let dir = Dir::new();
    let before = odt(
        "<text:p>Linden<text:span text:style-name=\"Fett\">weg </text:span><text:span>12</text:span></text:p>\
         <text:p>Name<text:tab/>Ort</text:p>\
         <text:p>a<text:s text:c=\"3\"/>b</text:p>\
         <text:p>Linden<text:line-break/>weg 12</text:p>",
    );
    let file = dir.put("a.odt", &before);
    assert_eq!(
        line(&replace(&[&file], OLD, NEW, &[]), &file),
        "vorher=1 ersetzt=1 danach=0"
    );
    assert_eq!(
        line(&replace(&[&file], "Name\tOrt", "X", &[]), &file),
        "vorher=1 ersetzt=1 danach=0"
    );
    assert_eq!(
        line(&replace(&[&file], "a  ", "Y", &[]), &file),
        "vorher=1 ersetzt=1 danach=0"
    );
    let xml = part(&file, "content.xml");
    let body = xml
        .split("<office:text>")
        .nth(1)
        .unwrap()
        .split("</office:text>")
        .next()
        .unwrap();
    assert_eq!(
        body,
        "<text:p>Am Mühlbach 7<text:span text:style-name=\"Fett\"></text:span><text:span></text:span></text:p>\
         <text:p>X</text:p>\
         <text:p>Y<text:s text:c=\"1\"/>b</text:p>\
         <text:p>Linden<text:line-break/>weg 12</text:p>"
    );
}

#[test]
fn a_line_break_is_not_crossed_and_a_text_box_is_its_own_paragraph() {
    let dir = Dir::new();
    let inner = para(&[run_of(OLD)]);
    let outer = format!(
        "<w:p>{}<w:r><w:pict><w:txbxContent>{inner}</w:txbxContent></w:pict></w:r>{}</w:p>",
        run_of("Vor "),
        run_of("nach")
    );
    let broken = "<w:p><w:r><w:t>Linden</w:t><w:br/><w:t>weg 12</w:t></w:r></w:p>";
    let file = dir.put("a.docx", &docx(&format!("{outer}{broken}")));
    assert_eq!(
        line(&replace(&[&file], OLD, NEW, &["--count-only"]), &file),
        "vorher=1"
    );
    assert_eq!(
        line(
            &replace(&[&file], "Vor nach", "x", &["--count-only"]),
            &file
        ),
        "vorher=1",
        "the nested paragraph is not part of its parent"
    );
    assert_eq!(
        line(
            &replace(&[&file], "Vor Lindenweg 12nach", "x", &["--count-only"]),
            &file
        ),
        "vorher=0"
    );
}

#[test]
fn several_hits_in_a_paragraph_and_special_characters() {
    let dir = Dir::new();
    let file = dir.put(
        "a.docx",
        &docx(&para(&[
            run_of("Müller &amp; Söhne, "),
            run_of("Müller &amp;"),
            run_of(" Söhne und Müller &amp; Söhne"),
        ])),
    );
    let done = replace(&[&file], "Müller & Söhne", "A<B & C>", &[]);
    assert_eq!(
        line(&done, &file),
        "vorher=3 ersetzt=3 danach=0",
        "{}",
        done.out
    );
    let xml = part(&file, "word/document.xml");
    assert_eq!(xml.matches("A&lt;B &amp; C&gt;").count(), 3, "{xml}");
}

#[test]
fn a_replacement_with_edge_spaces_keeps_them_in_word_and_in_odf() {
    let dir = Dir::new();
    let word = dir.put("a.docx", &docx("<w:p><w:r><w:t>Haus</w:t></w:r></w:p>"));
    replace(&[&word], "Haus", " Haus ", &[]);
    assert!(part(&word, "word/document.xml").contains("<w:t xml:space=\"preserve\"> Haus </w:t>"));
    let open = dir.put("a.odt", &odt("<text:p>x</text:p>"));
    replace(&[&open], "x", "a  b", &[]);
    assert!(part(&open, "content.xml").contains("<text:p>a <text:s text:c=\"1\"/>b</text:p>"));
}

#[test]
fn whole_paragraph_matches_only_a_paragraph_that_is_the_search() {
    let dir = Dir::new();
    let body = format!(
        "{}{}{}",
        para(&[run_of("Kopie an Kurt, Lindenweg 120, 00815 Birkenfurt.")]),
        para(&[run_of(OLD)]),
        para(&[run_of(&format!(" {OLD} "))])
    );
    let file = dir.put("a.docx", &docx(&body));
    let plain = replace(&[&file], OLD, NEW, &["--count-only"]);
    assert_eq!(
        line(&plain, &file),
        "vorher=3",
        "a plain search also finds the neighbour's number 120"
    );
    let whole = replace(&[&file], OLD, NEW, &["--whole-paragraph"]);
    assert_eq!(
        line(&whole, &file),
        "vorher=2 ersetzt=2 danach=0",
        "{}",
        whole.out
    );
    let xml = part(&file, "word/document.xml");
    assert!(
        xml.contains("Lindenweg 120, 00815 Birkenfurt.") && xml.contains("> Am Mühlbach 7 <"),
        "{xml}"
    );
}

#[test]
fn no_hit_leaves_the_file_untouched() {
    let dir = Dir::new();
    let before = docx(&para(&[run_of("nichts")]));
    let file = dir.put("a.docx", &before);
    let time = fs::metadata(&file).unwrap().mtime_nsec();
    let done = replace(&[&file], OLD, NEW, &[]);
    assert_eq!(
        (done.code, line(&done, &file).as_str()),
        (0, "vorher=0 ersetzt=0 danach=0")
    );
    assert_eq!(fs::read(&file).unwrap(), before);
    assert_eq!(fs::metadata(&file).unwrap().mtime_nsec(), time);
    assert_eq!(dir.names(), ["a.docx"]);
}

#[test]
fn count_only_changes_no_byte() {
    let dir = Dir::new();
    let before = docx(&para(&[run_of(OLD)]));
    let file = dir.put("a.docx", &before);
    let open = odt(&format!("<text:p>{OLD}</text:p>"));
    let other = dir.put("a.odt", &open);
    let done = replace(&[&file, &other], OLD, NEW, &["--count-only"]);
    assert_eq!(done.code, 0);
    assert_eq!(line(&done, &file), "vorher=1");
    assert_eq!(line(&done, &other), "vorher=1");
    assert!(
        done.out
            .lines()
            .last()
            .unwrap()
            .starts_with("Summe: Dateien=2 vorher=2"),
        "{}",
        done.out
    );
    assert_eq!(
        (fs::read(&file).unwrap(), fs::read(&other).unwrap()),
        (before, open)
    );
}

#[test]
fn metadata_comments_attributes_and_names_are_not_content() {
    let dir = Dir::new();
    let drawing = format!(
        "<w:p><w:r><w:drawing><wp:docPr xmlns:wp=\"w\" name=\"{OLD}\" descr=\"{OLD}\"/></w:drawing></w:r><w:r><w:instrText>{OLD}</w:instrText></w:r><w:r><w:delText>{OLD}</w:delText></w:r></w:p>"
    );
    let before = docx_with(
        &format!("{drawing}{}", para(&[run_of(OLD)])),
        &[(&format!("word/{OLD}.xml"), "<x/>".to_string())],
    );
    let file = dir.put("Lindenweg 12.docx", &before);
    let done = replace(&[&file], OLD, NEW, &[]);
    assert_eq!(
        line(&done, &file),
        "vorher=1 ersetzt=1 danach=0",
        "{}",
        done.out
    );
    let after = fs::read(&file).unwrap();
    only_changed(&before, &after, &["word/document.xml"]);
    let xml = part(&file, "word/document.xml");
    assert_eq!(
        xml.matches(OLD).count(),
        4,
        "attributes, field code and deleted text keep it: {xml}"
    );
    assert_eq!(
        dir.names(),
        ["Lindenweg 12.docx"],
        "the name of the file is not touched"
    );

    let open_before = odt_with(
        &format!(
            "<text:tracked-changes><text:changed-region><text:deletion><text:p>{OLD}</text:p></text:deletion></text:changed-region></text:tracked-changes><text:p>{OLD}<office:annotation><text:p>{OLD}</text:p></office:annotation></text:p><draw:frame draw:name=\"{OLD}\"><svg:title>{OLD}</svg:title></draw:frame>"
        ),
        "",
        &[],
    );
    let open = dir.put("b.odt", &open_before);
    let done = replace(&[&open], OLD, NEW, &[]);
    assert_eq!(
        line(&done, &open),
        "vorher=1 ersetzt=1 danach=0",
        "{}",
        done.out
    );
    only_changed(&open_before, &fs::read(&open).unwrap(), &["content.xml"]);
    assert_eq!(
        part(&open, "content.xml").matches(OLD).count(),
        4,
        "name, title, comment and deleted text keep it"
    );
}

#[test]
fn the_archive_keeps_its_shape_and_both_readers_still_open_it() {
    let dir = Dir::new();
    let before = bare_odt(&format!("<text:p>{OLD}</text:p><text:p>Rest</text:p>"));
    let file = dir.put("a.odt", &before);
    assert_eq!(
        line(&replace(&[&file], OLD, NEW, &[]), &file),
        "vorher=1 ersetzt=1 danach=0"
    );
    let bytes = fs::read(&file).unwrap();
    // The first entry is `mimetype`, stored, so that its text lies at a fixed place.
    assert_eq!(&bytes[30..38], b"mimetype");
    assert_eq!(&bytes[38..38 + MIME.len()], MIME.as_bytes());
    let all = entries(&bytes);
    assert_eq!(
        (all[0].0.as_str(), all[0].1),
        ("mimetype", CompressionMethod::Stored)
    );
    only_changed(&before, &bytes, &["content.xml"]);

    let office = run(&["office", file.to_str().unwrap()]);
    assert_eq!(office.code, 0, "{}{}", office.out, office.err);
    assert!(
        office.out.contains(NEW) && !office.out.contains("12</p>"),
        "{}",
        office.out
    );
    let scratch = Dir::new();
    let blocks = Command::new(env!("CARGO_BIN_EXE_lumen-document"))
        .args(["blocks", "odt", scratch.0.to_str().unwrap()])
        .stdin(fs::File::open(&file).unwrap())
        .output()
        .unwrap();
    let text = String::from_utf8_lossy(&blocks.stdout);
    assert!(
        blocks.status.success() && text.contains(NEW) && !text.contains(OLD),
        "{text}"
    );
}

#[test]
fn a_docx_stays_readable_for_office_and_blocks() {
    let dir = Dir::new();
    let file = dir.put(
        "a.docx",
        &bare_docx(&para(&[run_of("Linden"), run_of("weg 12")])),
    );
    assert_eq!(
        line(&replace(&[&file], OLD, NEW, &[]), &file),
        "vorher=1 ersetzt=1 danach=0"
    );
    let office = run(&["office", file.to_str().unwrap()]);
    assert!(
        office.code == 0 && office.out.contains(NEW),
        "{}{}",
        office.out,
        office.err
    );
    let scratch = Dir::new();
    let blocks = Command::new(env!("CARGO_BIN_EXE_lumen-document"))
        .args(["blocks", "docx", scratch.0.to_str().unwrap()])
        .stdin(fs::File::open(&file).unwrap())
        .output()
        .unwrap();
    let text = String::from_utf8_lossy(&blocks.stdout);
    assert!(blocks.status.success() && text.contains(NEW), "{text}");
}

#[test]
fn permissions_are_kept_and_no_temporary_file_is_left() {
    let dir = Dir::new();
    let file = dir.put("a.docx", &docx(&para(&[run_of(OLD)])));
    fs::set_permissions(&file, fs::Permissions::from_mode(0o640)).unwrap();
    assert_eq!(
        line(&replace(&[&file], OLD, NEW, &[]), &file),
        "vorher=1 ersetzt=1 danach=0"
    );
    assert_eq!(
        fs::metadata(&file).unwrap().permissions().mode() & 0o7777,
        0o640
    );
    assert_eq!(dir.names(), ["a.docx"]);
}

// ---- what is refused ----

#[test]
fn damaged_unsupported_and_missing_files_are_reported_and_left_alone_while_the_others_are_done() {
    let dir = Dir::new();
    let good_bytes = docx(&para(&[run_of(OLD)]));
    let good = dir.put("good.docx", &good_bytes);
    let junk = dir.put("junk.docx", b"this is not a zip package at all");
    let cut = dir.put("cut.odt", &odt(&format!("<text:p>{OLD}</text:p>"))[..60]);
    let sheet = dir.put("table.xlsx", &docx(&para(&[run_of(OLD)])));
    let text = dir.put("note.txt", OLD.as_bytes());
    let binary = dir.put("note.bin", OLD.as_bytes());
    let bad_xml = dir.put(
        "bad.docx",
        &package(&[("word/document.xml", b"<w:document><w:p>Lindenweg 12", false)]),
    );
    let missing = dir.0.join("gone.docx");
    let others: Vec<Vec<u8>> = [&junk, &cut, &sheet, &binary, &bad_xml]
        .iter()
        .map(|p| fs::read(p).unwrap())
        .collect();

    let done = replace(
        &[
            &junk, &cut, &sheet, &binary, &bad_xml, &missing, &good, &text,
        ],
        OLD,
        NEW,
        &[],
    );
    assert_eq!(done.code, 1, "{}", done.out);
    for path in [&junk, &cut, &sheet, &binary, &bad_xml, &missing] {
        let said = line(&done, path);
        assert!(
            said.starts_with("Fehler: ") && said.contains("unverändert"),
            "{said}"
        );
    }
    assert!(
        line(&done, &sheet).contains(".docx") && line(&done, &sheet).contains(".odt"),
        "names what is supported"
    );
    assert_eq!(line(&done, &good), "vorher=1 ersetzt=1 danach=0");
    assert_eq!(line(&done, &text), "vorher=1 ersetzt=1 danach=0");
    assert_eq!(fs::read(&text).unwrap(), NEW.as_bytes());
    let last = done.out.lines().last().unwrap();
    assert!(
        last.starts_with("Summe: Dateien=8") && last.contains("Fehler=6"),
        "{last}"
    );
    let now: Vec<Vec<u8>> = [&junk, &cut, &sheet, &binary, &bad_xml]
        .iter()
        .map(|p| fs::read(p).unwrap())
        .collect();
    assert_eq!(now, others, "failed files are untouched");
    assert_ne!(fs::read(&good).unwrap(), good_bytes);
    assert_eq!(
        dir.names(),
        [
            "bad.docx",
            "cut.odt",
            "good.docx",
            "junk.docx",
            "note.bin",
            "note.txt",
            "table.xlsx"
        ]
    );
}

#[test]
fn macros_signatures_and_encryption_are_refused_unchanged() {
    let dir = Dir::new();
    let body = para(&[run_of(OLD)]);
    let content = format!("<text:p>{OLD}</text:p>");
    let cases: Vec<(&str, Vec<u8>)> = vec![
        ("macro.docx", docx_with(&body, &[("word/vbaProject.bin", "x".into())])),
        ("signed.docx", docx_with(&body, &[("_xmlsignatures/sig1.xml", "<Signature/>".into())])),
        ("signed.odt", odt_with(&content, "", &[("META-INF/documentsignatures.xml", "<s/>")])),
        ("basic.odt", odt_with(&content, "", &[("Basic/Standard/Module1.xml", "<m/>")])),
        ("scripts.odt", odt_with(&content, "", &[("Scripts/python/a.py", "print(1)")])),
        (
            "locked.odt",
            package(&[
                ("mimetype", MIME.as_bytes(), true),
                ("content.xml", b"opaque encrypted bytes", false),
                ("META-INF/manifest.xml", b"<manifest:manifest xmlns:manifest=\"m\"><manifest:file-entry><manifest:encryption-data/></manifest:file-entry></manifest:manifest>", false),
            ]),
        ),
    ];
    for (name, bytes) in cases {
        let file = dir.put(name, &bytes);
        let done = replace(&[&file], OLD, NEW, &[]);
        let said = line(&done, &file);
        assert!(
            done.code == 1 && said.starts_with("Fehler: ") && said.contains("unverändert"),
            "{name}: {said}"
        );
        assert_eq!(fs::read(&file).unwrap(), bytes, "{name}");
    }
}

#[test]
fn unsafe_paths_links_and_huge_parts_are_refused() {
    let dir = Dir::new();
    let body = para(&[run_of(OLD)]);
    let slip = package(&[
        (
            "word/document.xml",
            format!("<w:document {W}><w:body>{body}</w:body></w:document>").as_bytes(),
            false,
        ),
        ("../evil.xml", b"x", false),
    ]);
    let huge = vec![0u8; 70 * 1024 * 1024];
    let bomb = package(&[
        (
            "word/document.xml",
            format!("<w:document {W}><w:body>{body}</w:body></w:document>").as_bytes(),
            false,
        ),
        ("word/media/big.bin", &huge, false),
    ]);
    for (name, bytes) in [("slip.docx", slip), ("bomb.docx", bomb)] {
        let file = dir.put(name, &bytes);
        let done = replace(&[&file], OLD, NEW, &[]);
        assert!(
            done.code == 1 && line(&done, &file).starts_with("Fehler: "),
            "{name}: {}",
            done.out
        );
        assert_eq!(fs::read(&file).unwrap(), bytes, "{name}");
    }
    let target = dir.put("target.docx", &docx(&body));
    let link = dir.0.join("link.docx");
    std::os::unix::fs::symlink(&target, &link).unwrap();
    let done = replace(&[&link], OLD, NEW, &[]);
    assert!(
        done.code == 1 && line(&done, &link).starts_with("Fehler: "),
        "{}",
        done.out
    );
    assert_eq!(fs::read(&target).unwrap(), docx(&body));
    assert!(
        fs::symlink_metadata(&link)
            .unwrap()
            .file_type()
            .is_symlink()
    );
}

#[test]
fn bad_calls_are_refused_before_any_file_is_touched() {
    let dir = Dir::new();
    let before = docx(&para(&[run_of(OLD)]));
    let file = dir.put("a.docx", &before);
    let path = file.to_str().unwrap();
    for args in [
        vec!["replace", path, "--search", "", "--replace", "x"],
        vec!["replace", path, "--search", "a\nb", "--replace", "x"],
        vec!["replace", path, "--search", OLD, "--replace", "a\nb"],
        vec!["replace", path, "--search", OLD, "--replace", "a\tb"],
        vec!["replace", path, "--search", OLD],
        vec!["replace", path, "--replace", "x"],
        vec!["replace", "--search", OLD, "--replace", "x"],
        vec![
            "replace",
            path,
            "--search",
            OLD,
            "--replace",
            "x",
            "--regex",
        ],
    ] {
        let done = run(&args);
        assert_eq!(done.code, 2, "{args:?}: {}{}", done.out, done.err);
        assert!(done.err.contains("replace"), "{args:?}: {}", done.err);
    }
    assert_eq!(fs::read(&file).unwrap(), before);
}

#[test]
fn a_replacement_that_contains_the_search_is_no_warning_but_a_cascade_is() {
    let dir = Dir::new();
    let file = dir.put("a.docx", &docx(&para(&[run_of("xay")])));
    let grows = replace(&[&file], "a", "aa", &[]);
    assert_eq!(
        (grows.code, line(&grows, &file).as_str()),
        (0, "vorher=1 ersetzt=1 danach=2")
    );
    let cascade = dir.put("b.docx", &docx(&para(&[run_of("aaaa")])));
    let done = replace(&[&cascade], "aa", "a", &[]);
    let said = line(&done, &cascade);
    assert_eq!(done.code, 1, "{}", done.out);
    assert!(
        said.starts_with("vorher=2 ersetzt=2 danach=1") && said.contains("Warnung"),
        "{said}"
    );
}

#[test]
fn without_arguments_and_with_help_every_command_is_listed() {
    let none = run(&[]);
    assert_eq!(none.code, 2);
    let help = run(&["--help"]);
    assert_eq!(help.code, 0, "{}", help.err);
    for text in [&none.err, &help.out] {
        for command in [
            "office ",
            "blocks ",
            "view ",
            "replace ",
            "create ",
            "pdf-info",
            "pdf-export",
            "search",
            "zip ",
        ] {
            assert!(text.contains(command), "{command} missing in {text}");
        }
    }
    assert!(
        run(&["replace", "--help"])
            .out
            .contains("--whole-paragraph")
    );
}

#[test]
fn an_empty_replacement_deletes_and_a_hit_may_not_start_in_a_space_element() {
    let dir = Dir::new();
    let word = dir.put(
        "a.docx",
        &docx(&para(&[run_of("Hallo"), run_of(" Wel"), run_of("t!")])),
    );
    let done = replace(&[&word], " Welt", "", &[]);
    assert_eq!(
        line(&done, &word),
        "vorher=1 ersetzt=1 danach=0",
        "{}",
        done.out
    );
    assert!(part(&word, "word/document.xml").contains("<w:t xml:space=\"preserve\">Hallo</w:t>"));
    assert!(part(&word, "word/document.xml").contains("<w:t xml:space=\"preserve\">!</w:t>"));

    let before = odt("<text:p>a<text:s text:c=\"2\"/>12</text:p>");
    let open = dir.put("a.odt", &before);
    let done = replace(&[&open], " 12", "X", &[]);
    assert_eq!(done.code, 1, "{}", done.out);
    assert!(line(&done, &open).starts_with("Fehler: "), "{}", done.out);
    assert_eq!(fs::read(&open).unwrap(), before);
    // Starting with a letter, the same text is found.
    assert_eq!(
        line(&replace(&[&open], "a  12", "X", &[]), &open),
        "vorher=1 ersetzt=1 danach=0"
    );
}

#[test]
fn a_word_text_that_says_default_space_handling_keeps_its_edge_spaces_too() {
    let dir = Dir::new();
    let file = dir.put(
        "a.docx",
        &docx("<w:p><w:r><w:t xml:space=\"default\">Haus</w:t></w:r></w:p>"),
    );
    assert_eq!(
        line(&replace(&[&file], "Haus", " Heim ", &[]), &file),
        "vorher=1 ersetzt=1 danach=0"
    );
    assert!(part(&file, "word/document.xml").contains("<w:t xml:space=\"preserve\"> Heim </w:t>"));
}

#[test]
fn a_paragraph_as_word_writes_it_with_marks_links_and_revisions_between_the_runs() {
    let dir = Dir::new();
    let paragraph = "<w:p w:rsidR=\"00A1\"><w:pPr><w:pStyle w:val=\"Standard\"/><w:rPr><w:b/></w:rPr></w:pPr>\
        <w:bookmarkStart w:id=\"0\" w:name=\"_GoBack\"/><w:r w:rsidRPr=\"00B2\"><w:rPr><w:lang w:val=\"de-DE\"/></w:rPr><w:t>Lin</w:t></w:r>\
        <w:proofErr w:type=\"spellStart\"/><w:r><w:t>den</w:t></w:r><w:proofErr w:type=\"spellEnd\"/>\
        <w:hyperlink w:anchor=\"x\"><w:r><w:rPr><w:rStyle w:val=\"Hyperlink\"/></w:rPr><w:t xml:space=\"preserve\">weg </w:t></w:r></w:hyperlink>\
        <w:ins w:id=\"3\" w:author=\"a\"><w:r><w:t>12</w:t></w:r></w:ins><w:bookmarkEnd w:id=\"0\"/></w:p>";
    let file = dir.put("a.docx", &docx(paragraph));
    assert_eq!(
        line(&replace(&[&file], OLD, NEW, &[]), &file),
        "vorher=1 ersetzt=1 danach=0"
    );
    let xml = part(&file, "word/document.xml");
    let body = xml
        .split("<w:body>")
        .nth(1)
        .unwrap()
        .split("</w:body>")
        .next()
        .unwrap();
    assert_eq!(
        body,
        paragraph
            .replace(">Lin</w:t>", ">Am Mühlbach 7</w:t>")
            .replace(">den</w:t>", "></w:t>")
            .replace(">weg </w:t>", "></w:t>")
            .replace(">12</w:t>", "></w:t>")
    );
}

// ---- cells of .xlsx and .ods ----

const SHEET: &str = "xmlns=\"http://schemas.openxmlformats.org/spreadsheetml/2006/main\" xmlns:r=\"http://schemas.openxmlformats.org/officeDocument/2006/relationships\"";
const RELS: &str = "xmlns=\"http://schemas.openxmlformats.org/package/2006/relationships\"";
const CALC: &str = "xmlns:of=\"urn:oasis:names:tc:opendocument:xmlns:of:1.2\" xmlns:calcext=\"urn:org:documentfoundation:names:experimental:calc:xmlns:calcext:1.0\"";

const ROWS: &str = "<row r=\"1\" spans=\"1:2\"><c r=\"A1\" t=\"s\"><v>0</v></c><c r=\"B1\" s=\"1\"><v>500</v></c></row>\
<row r=\"2\" spans=\"1:2\"><c r=\"A2\" t=\"s\"><v>1</v></c><c r=\"B2\" s=\"1\"><v>120</v></c></row>\
<row r=\"4\" spans=\"1:2\"><c r=\"B4\" s=\"1\"><f>SUM(B1:B2)</f><v>620</v></c></row>";
const YEAR: &str = "<row r=\"1\"><c r=\"A1\" s=\"1\"><f>Haushalt!B4*12</f><v>7440</v></c><c r=\"B1\" t=\"str\"><f>Haushalt!A1&amp;\"!\"</f><v>Miete!</v></c></row>";

struct Book<'a> {
    /// The rows of "Haushalt" and what follows its `sheetData`.
    rows: &'a str,
    after: &'a str,
    /// The `sheetData` of "Jahr 2026" as a whole element.
    year: String,
    /// What follows `sheets` in the workbook.
    workbook: &'a str,
    extra: Vec<(&'a str, String)>,
}

impl Default for Book<'_> {
    fn default() -> Self {
        Book {
            rows: ROWS,
            after: "",
            year: format!("<sheetData>{YEAR}</sheetData>"),
            workbook: "<calcPr calcId=\"191029\"/>",
            extra: Vec::new(),
        }
    }
}

/// A workbook as Excel writes it, with parts the tool knows nothing about.
fn xlsx(book: Book) -> Vec<u8> {
    let types = "<?xml version=\"1.0\"?><Types xmlns=\"http://schemas.openxmlformats.org/package/2006/content-types\"><Default Extension=\"xml\" ContentType=\"application/xml\"/><Override PartName=\"/xl/calcChain.xml\" ContentType=\"application/vnd.openxmlformats-officedocument.spreadsheetml.calcChain+xml\"/></Types>";
    let workbook = format!(
        "<?xml version=\"1.0\"?><workbook {SHEET}><sheets><sheet name=\"Haushalt\" sheetId=\"1\" r:id=\"rId1\"/><sheet name=\"Jahr 2026\" sheetId=\"2\" r:id=\"rId2\"/></sheets>{}</workbook>",
        book.workbook
    );
    let rels = format!(
        "<?xml version=\"1.0\"?><Relationships {RELS}><Relationship Id=\"rId1\" Type=\"t\" Target=\"worksheets/sheet1.xml\"/><Relationship Id=\"rId2\" Type=\"t\" Target=\"worksheets/sheet2.xml\"/><Relationship Id=\"rId3\" Type=\"t\" Target=\"sharedStrings.xml\"/><Relationship Id=\"rId5\" Type=\"t\" Target=\"calcChain.xml\"/></Relationships>"
    );
    let strings = format!(
        "<sst {SHEET} count=\"2\" uniqueCount=\"2\"><si><t>Miete</t></si><si><t>Strom</t></si></sst>"
    );
    let sheet = format!(
        "<?xml version=\"1.0\"?><worksheet {SHEET}><dimension ref=\"A1:B4\"/><cols><col min=\"4\" max=\"4\" style=\"2\"/></cols><sheetData>{}</sheetData>{}</worksheet>",
        book.rows, book.after
    );
    let year = format!("<worksheet {SHEET}>{}</worksheet>", book.year);
    let chain =
        format!("<calcChain {SHEET}><c r=\"B4\" i=\"1\"/><c r=\"A1\" i=\"2\"/></calcChain>");
    let mut parts: Vec<(&str, Vec<u8>)> = vec![
        ("[Content_Types].xml", types.into()),
        ("xl/workbook.xml", workbook.into_bytes()),
        ("xl/_rels/workbook.xml.rels", rels.into_bytes()),
        ("xl/sharedStrings.xml", strings.into_bytes()),
        ("xl/worksheets/sheet1.xml", sheet.into_bytes()),
        ("xl/worksheets/sheet2.xml", year.into_bytes()),
        ("xl/calcChain.xml", chain.into_bytes()),
        (
            "xl/charts/chart1.xml",
            b"<chart><numCache>620</numCache></chart>".to_vec(),
        ),
        ("xl/media/logo.png", PICTURE.to_vec()),
    ];
    for (name, xml) in book.extra {
        parts.push((name, xml.into_bytes()));
    }
    let refs: Vec<(&str, &[u8], bool)> = parts
        .iter()
        .map(|(n, b)| (*n, b.as_slice(), false))
        .collect();
    package(&refs)
}

const TABLES: &str = "<table:table table:name=\"Haushalt\"><table:table-column table:number-columns-repeated=\"20\"/>\
<table:table-header-rows><table:table-row><table:table-cell office:value-type=\"string\" calcext:value-type=\"string\"><text:p>Posten</text:p></table:table-cell><table:table-cell table:number-columns-spanned=\"2\" table:number-rows-spanned=\"1\" office:value-type=\"string\"><text:p>Verbunden</text:p></table:table-cell><table:covered-table-cell/></table:table-row></table:table-header-rows>\
<table:table-row><table:table-cell table:style-name=\"ce1\" office:value-type=\"currency\" office:currency=\"EUR\" office:value=\"500\" calcext:value-type=\"currency\"><office:annotation><text:p>Notiz</text:p></office:annotation><text:p>500,00 €</text:p><draw:frame draw:name=\"Bild\"/></table:table-cell><table:table-cell table:formula=\"of:=[.A2]*2\" office:value-type=\"float\" office:value=\"1000\" calcext:value-type=\"float\"><text:p>1000</text:p></table:table-cell></table:table-row>\
<table:table-row table:style-name=\"ro1\" table:number-rows-repeated=\"5\"><table:table-cell table:style-name=\"ce2\" table:number-columns-repeated=\"4\"/></table:table-row>\
<table:table-row table:number-rows-repeated=\"1048569\"><table:table-cell table:number-columns-repeated=\"16384\"/></table:table-row></table:table>\
<table:table table:name=\"Jahr 2026\"><table:table-row><table:table-cell table:formula=\"of:=[$Haushalt.A2]*12\" office:value-type=\"float\" office:value=\"6000\"><text:p>6000</text:p></table:table-cell><table:table-cell table:number-matrix-columns-spanned=\"1\" table:number-matrix-rows-spanned=\"2\" table:formula=\"of:=[$Haushalt.A2:.A3]*10\" office:value-type=\"float\" office:value=\"5000\"><text:p>5000</text:p></table:table-cell></table:table-row>\
<table:table-row><table:table-cell/><table:table-cell office:value-type=\"float\" office:value=\"70\"><text:p>70</text:p></table:table-cell></table:table-row></table:table>";

fn ods_with(tables: &str, extra: &[(&str, &str)]) -> Vec<u8> {
    let content = format!(
        "<?xml version=\"1.0\" encoding=\"UTF-8\"?><office:document-content {OPEN} {CALC}><office:body><office:spreadsheet>{tables}</office:spreadsheet></office:body></office:document-content>"
    );
    let styles = format!("<office:document-styles {OPEN}/>");
    let manifest = "<manifest:manifest xmlns:manifest=\"urn:oasis:names:tc:opendocument:xmlns:manifest:1.0\"/>";
    let mut parts: Vec<(&str, &[u8], bool)> = vec![
        (
            "mimetype",
            b"application/vnd.oasis.opendocument.spreadsheet",
            true,
        ),
        ("content.xml", content.as_bytes(), false),
        ("styles.xml", styles.as_bytes(), false),
        ("Object 1/content.xml", b"<chart>620</chart>", false),
        ("META-INF/manifest.xml", manifest.as_bytes(), false),
    ];
    for (name, xml) in extra {
        parts.push((name, xml.as_bytes(), false));
    }
    package(&parts)
}

fn ods() -> Vec<u8> {
    ods_with(TABLES, &[])
}

fn cells(files: &[&Path], rest: &[&str]) -> Run {
    let mut args = vec!["replace"];
    args.extend(files.iter().map(|f| f.to_str().unwrap()));
    args.extend(rest);
    run(&args)
}

fn said(done: &Run, path: &Path, cell: &str) -> String {
    let prefix = format!("{}: {cell}: ", path.display());
    done.out
        .lines()
        .find_map(|l| l.strip_prefix(&prefix).map(String::from))
        .unwrap_or_else(|| panic!("no line for {cell}: {}{}", done.out, done.err))
}

/// What `blocks`, the command a model reads a sheet with, says about the file.
fn read_blocks(path: &Path) -> String {
    let scratch = Dir::new();
    let format = path.extension().unwrap().to_str().unwrap();
    let done = Command::new(env!("CARGO_BIN_EXE_lumen-document"))
        .args(["blocks", format, scratch.0.to_str().unwrap()])
        .stdin(fs::File::open(path).unwrap())
        .output()
        .unwrap();
    assert!(
        done.status.success(),
        "{}",
        String::from_utf8_lossy(&done.stdout)
    );
    String::from_utf8(done.stdout).unwrap()
}

/// The call failed for this file with a message holding `why`, and the file is what it was.
fn refused(path: &Path, rest: &[&str], why: &str) {
    let before = fs::read(path).unwrap();
    let done = cells(&[path], rest);
    let told = line(&done, path);
    assert!(
        done.code == 1 && told.starts_with("Fehler: ") && told.contains("(Datei unverändert)"),
        "{rest:?}: {}{}",
        done.out,
        done.err
    );
    assert!(told.contains(why), "{rest:?}: {why} missing in {told}");
    assert_eq!(fs::read(path).unwrap(), before, "{rest:?}");
}

#[test]
fn a_cell_of_an_xlsx_is_changed_and_the_line_carries_the_proof() {
    let dir = Dir::new();
    let before = xlsx(Book::default());
    let file = dir.put("h.xlsx", &before);
    fs::set_permissions(&file, fs::Permissions::from_mode(0o640)).unwrap();
    let done = cells(&[&file], &["--cell", "Haushalt!B1", "--number", "650.50"]);
    assert_eq!(done.code, 0, "{}{}", done.out, done.err);
    assert_eq!(
        said(&done, &file, "Haushalt!B1"),
        "vorher=\"500\" ersetzt=1 danach=\"650.5\""
    );
    assert_eq!(
        done.out.lines().last().unwrap(),
        "Summe: Dateien=1 Zellen=1 ersetzt=1 Fehler=0"
    );
    assert!(
        part(&file, "xl/worksheets/sheet1.xml").contains("<c r=\"B1\" s=\"1\"><v>650.5</v></c>")
    );
    only_changed(
        &before,
        &fs::read(&file).unwrap(),
        &[
            "xl/workbook.xml",
            "xl/worksheets/sheet1.xml",
            "xl/worksheets/sheet2.xml",
        ],
    );
    assert!(read_blocks(&file).contains("Haushalt!B1: 650.5"));
    assert_eq!(fs::metadata(&file).unwrap().mode() & 0o777, 0o640);
    assert_eq!(dir.names(), ["h.xlsx"]);
}

#[test]
fn text_number_and_formula_go_into_one_call_and_shared_strings_stay() {
    let dir = Dir::new();
    let file = dir.put("h.xlsx", &xlsx(Book::default()));
    let strings = part(&file, "xl/sharedStrings.xml");
    let done = cells(
        &[&file],
        &[
            "--cell",
            "Haushalt!A1",
            "--text",
            "00815 & <Söhne>",
            "--cell",
            "'Jahr 2026'!C3",
            "--formula",
            "=SUM(Haushalt!B1:B2)",
            "--cell",
            "Haushalt!A2",
            "--text",
            "",
        ],
    );
    assert_eq!(done.code, 0, "{}{}", done.out, done.err);
    assert_eq!(
        said(&done, &file, "Haushalt!A1"),
        "vorher=\"Miete\" ersetzt=1 danach=\"00815 & <Söhne>\""
    );
    assert_eq!(
        said(&done, &file, "'Jahr 2026'!C3"),
        "vorher=\"\" ersetzt=1 danach=\"[formula; no saved value] SUM(Haushalt!B1:B2)\""
    );
    assert_eq!(
        said(&done, &file, "Haushalt!A2"),
        "vorher=\"Strom\" ersetzt=1 danach=\"\""
    );
    assert_eq!(part(&file, "xl/sharedStrings.xml"), strings);
    let sheet = part(&file, "xl/worksheets/sheet1.xml");
    assert!(sheet.contains("<c r=\"A1\" t=\"inlineStr\"><is><t xml:space=\"preserve\">00815 &amp; &lt;Söhne&gt;</t></is></c>"), "{sheet}");
    assert!(sheet.contains("<c r=\"A2\"/>"), "{sheet}");
    let year = part(&file, "xl/worksheets/sheet2.xml");
    assert!(
        year.contains("<row r=\"3\"><c r=\"C3\"><f>SUM(Haushalt!B1:B2)</f></c></row></sheetData>"),
        "{year}"
    );
    assert!(read_blocks(&file).contains("Haushalt!A1: 00815 & <Söhne>"));
}

#[test]
fn no_saved_formula_result_survives_a_change_and_the_receipt_says_so() {
    let dir = Dir::new();
    let rows = "<row r=\"1\"><c r=\"B1\"><v>500</v></c><c r=\"C1\"><f t=\"array\" ref=\"C1:C2\">B1:B2*2</f><v>1000</v></c><c r=\"D1\"><f t=\"shared\" ref=\"D1:D2\" si=\"0\">B1+1</f><v>501</v></c></row>\
        <row r=\"2\"><c r=\"B2\"><v>120</v></c><c r=\"C2\"><v>240</v></c><c r=\"D2\"><f t=\"shared\" si=\"0\"/><v>121</v></c></row>";
    let file = dir.put(
        "h.xlsx",
        &xlsx(Book {
            rows,
            ..Book::default()
        }),
    );
    let done = cells(&[&file], &["--cell", "Haushalt!B1", "--number", "700"]);
    assert_eq!(done.code, 0, "{}{}", done.out, done.err);
    assert!(
        done.out.contains("Formelergebnisse entfernt=6") && done.out.contains("erst beim Öffnen"),
        "{}",
        done.out
    );
    let sheet = part(&file, "xl/worksheets/sheet1.xml");
    for gone in ["<v>1000</v>", "<v>240</v>", "<v>501</v>", "<v>121</v>"] {
        assert!(!sheet.contains(gone), "{gone} still in {sheet}");
    }
    assert!(
        sheet.contains("<v>700</v>") && sheet.contains("<v>120</v>"),
        "{sheet}"
    );
    assert!(
        sheet.contains("B1:B2*2</f>") && sheet.contains("<f t=\"shared\" si=\"0\"/>"),
        "{sheet}"
    );
    let year = part(&file, "xl/worksheets/sheet2.xml");
    assert!(
        !year.contains("<v>") && !year.contains("t=\"str\""),
        "{year}"
    );
    assert!(
        part(&file, "xl/workbook.xml").contains("<calcPr calcId=\"191029\" fullCalcOnLoad=\"1\"/>")
    );
    assert!(read_blocks(&file).contains("Jahr 2026!A1: [formula; no saved value] Haushalt!B4*12"));
}

#[test]
fn the_recalculation_flag_is_inserted_in_order_and_a_book_without_formulas_keeps_its_workbook() {
    let dir = Dir::new();
    let file = dir.put(
        "a.xlsx",
        &xlsx(Book {
            workbook: "<definedNames/><pivotCaches/>",
            ..Book::default()
        }),
    );
    assert_eq!(
        cells(&[&file], &["--cell", "Haushalt!B1", "--number", "1"]).code,
        0
    );
    let workbook = part(&file, "xl/workbook.xml");
    assert!(
        workbook.contains("<definedNames/><calcPr fullCalcOnLoad=\"1\"/><pivotCaches/>"),
        "{workbook}"
    );

    let before = xlsx(Book {
        rows: "<row r=\"1\"><c r=\"B1\"><v>500</v></c></row>",
        year: "<sheetData/>".into(),
        ..Book::default()
    });
    let plain = dir.put("b.xlsx", &before);
    let done = cells(&[&plain], &["--cell", "Haushalt!B1", "--number", "1"]);
    assert_eq!(done.code, 0, "{}{}", done.out, done.err);
    assert!(!done.out.contains("Formel"), "{}", done.out);
    only_changed(
        &before,
        &fs::read(&plain).unwrap(),
        &["xl/worksheets/sheet1.xml"],
    );
}

#[test]
fn missing_xlsx_cells_and_rows_are_created_in_order_with_the_row_or_column_style() {
    let dir = Dir::new();
    let rows = "<row r=\"1\" spans=\"1:2\"><c r=\"A1\"><v>1</v></c></row><row r=\"5\" s=\"1\" customFormat=\"1\"/>";
    let file = dir.put(
        "a.xlsx",
        &xlsx(Book {
            rows,
            year: "<sheetData/>".into(),
            ..Book::default()
        }),
    );
    let done = cells(
        &[&file],
        &[
            "--cell",
            "Haushalt!AA1",
            "--number",
            "27",
            "--cell",
            "Haushalt!C1",
            "--number",
            "3",
            "--cell",
            "Haushalt!R3C4",
            "--number",
            "0.19",
            "--cell",
            "Haushalt!E5",
            "--number",
            "-5",
            "--cell",
            "Haushalt!B7",
            "--number",
            "1e3",
            "--cell",
            "Jahr 2026!B2",
            "--text",
            "neu",
        ],
    );
    assert_eq!(done.code, 0, "{}{}", done.out, done.err);
    assert_eq!(
        said(&done, &file, "Haushalt!R3C4"),
        "vorher=\"\" ersetzt=1 danach=\"0.19\""
    );
    let sheet = part(&file, "xl/worksheets/sheet1.xml");
    let data = "<sheetData><row r=\"1\"><c r=\"A1\"><v>1</v></c><c r=\"C1\"><v>3</v></c><c r=\"AA1\"><v>27</v></c></row>\
        <row r=\"3\"><c r=\"D3\" s=\"2\"><v>0.19</v></c></row>\
        <row r=\"5\" s=\"1\" customFormat=\"1\"><c r=\"E5\" s=\"1\"><v>-5</v></c></row>\
        <row r=\"7\"><c r=\"B7\"><v>1000</v></c></row></sheetData>";
    assert!(sheet.contains(data), "{sheet}");
    assert!(sheet.contains("<dimension ref=\"A1:AA7\"/>"), "{sheet}");
    let year = part(&file, "xl/worksheets/sheet2.xml");
    assert!(
        year.contains("<sheetData><row r=\"2\"><c r=\"B2\" t=\"inlineStr\">"),
        "{year}"
    );
    assert!(year.contains("</row></sheetData>"), "{year}");
}

#[test]
fn a_prefixed_sheet_keeps_its_prefix() {
    let dir = Dir::new();
    let sheet = "<x:worksheet xmlns:x=\"http://schemas.openxmlformats.org/spreadsheetml/2006/main\"><x:sheetData><x:row r=\"1\"><x:c r=\"A1\"><x:v>1</x:v></x:c></x:row></x:sheetData></x:worksheet>";
    let workbook = format!(
        "<workbook {SHEET}><sheets><sheet name=\"P\" sheetId=\"1\" r:id=\"rId1\"/></sheets></workbook>"
    );
    let rels = format!(
        "<Relationships {RELS}><Relationship Id=\"rId1\" Target=\"worksheets/sheet1.xml\"/></Relationships>"
    );
    let file = dir.put(
        "p.xlsx",
        &package(&[
            ("xl/workbook.xml", workbook.as_bytes(), false),
            ("xl/_rels/workbook.xml.rels", rels.as_bytes(), false),
            ("xl/worksheets/sheet1.xml", sheet.as_bytes(), false),
        ]),
    );
    let done = cells(
        &[&file],
        &[
            "--cell",
            "P!A1",
            "--text",
            "a",
            "--cell",
            "P!B2",
            "--formula",
            "A1",
        ],
    );
    assert_eq!(done.code, 0, "{}{}", done.out, done.err);
    let now = part(&file, "xl/worksheets/sheet1.xml");
    assert!(
        now.contains(
            "<x:c r=\"A1\" t=\"inlineStr\"><x:is><x:t xml:space=\"preserve\">a</x:t></x:is></x:c>"
        ),
        "{now}"
    );
    assert!(
        now.contains("<x:row r=\"2\"><x:c r=\"B2\"><x:f>A1</x:f></x:c></x:row>"),
        "{now}"
    );
}

#[test]
fn a_formula_replaced_by_a_value_takes_the_calculation_chain_with_it() {
    let dir = Dir::new();
    let before = xlsx(Book::default());
    let file = dir.put("h.xlsx", &before);
    let done = cells(&[&file], &["--cell", "Haushalt!B4", "--number", "1"]);
    assert_eq!(done.code, 0, "{}{}", done.out, done.err);
    assert_eq!(
        said(&done, &file, "Haushalt!B4"),
        "vorher=\"620 [saved value; formula: SUM(B1:B2)]\" ersetzt=1 danach=\"1\""
    );
    let now = entries(&fs::read(&file).unwrap());
    let names: Vec<&str> = now.iter().map(|e| e.0.as_str()).collect();
    let mut expected: Vec<String> = entries(&before).into_iter().map(|e| e.0).collect();
    expected.retain(|name| name != "xl/calcChain.xml");
    assert_eq!(names, expected);
    assert!(!part(&file, "[Content_Types].xml").contains("calcChain"));
    assert!(!part(&file, "xl/_rels/workbook.xml.rels").contains("calcChain"));
    assert!(part(&file, "xl/_rels/workbook.xml.rels").contains("sharedStrings.xml"));
}

#[test]
fn xlsx_cells_that_cannot_be_changed_safely_are_refused_and_name_the_reason() {
    let dir = Dir::new();
    let rows = "<row r=\"1\"><c r=\"A1\"><f t=\"shared\" ref=\"A1:A2\" si=\"0\">B1</f><v>1</v></c><c r=\"C1\"><f t=\"array\" ref=\"C1:C2\">B1:B2</f><v>1</v></c></row>\
        <row r=\"2\"><c r=\"A2\"><f t=\"shared\" si=\"0\"/><v>1</v></c><c r=\"C2\"><v>1</v></c></row>";
    let relations = format!(
        "<Relationships {RELS}><Relationship Id=\"rId1\" Type=\"t\" Target=\"../tables/table1.xml\"/></Relationships>"
    );
    let table =
        format!("<table {SHEET} name=\"Kosten\" ref=\"G1:H3\"><tableColumns count=\"2\"/></table>");
    let file = dir.put(
        "h.xlsx",
        &xlsx(Book {
            rows,
            after: "<mergeCells count=\"1\"><mergeCell ref=\"D1:F1\"/></mergeCells>",
            extra: vec![
                ("xl/worksheets/_rels/sheet1.xml.rels", relations),
                ("xl/tables/table1.xml", table),
            ],
            ..Book::default()
        }),
    );
    refused(
        &file,
        &["--cell", "Haushalt!A1", "--number", "2"],
        "gemeinsame Formel",
    );
    refused(&file, &["--cell", "Haushalt!C2", "--number", "2"], "C1:C2");
    refused(&file, &["--cell", "Haushalt!C1", "--number", "2"], "C1:C2");
    refused(&file, &["--cell", "Haushalt!E1", "--text", "x"], "D1");
    refused(&file, &["--cell", "Haushalt!H1", "--text", "x"], "Kosten");
    refused(
        &file,
        &["--cell", "Fehlt!A1", "--text", "x"],
        "Haushalt, Jahr 2026",
    );
    refused(
        &file,
        &["--cell", "Haushalt!B9", "--formula", "of:=SUM([.B1:.B2])"],
        ".ods",
    );
    refused(
        &file,
        &["--cell", "Haushalt!B9", "--formula", "SUM(B1;B2)"],
        "Komma",
    );
    refused(
        &file,
        &["--cell", "Haushalt!B9", "--formula", "SUM(B1,B2"],
        "Klammern",
    );
    // One refused cell leaves the whole file as it was, the other cells included.
    refused(
        &file,
        &[
            "--cell",
            "Haushalt!B9",
            "--number",
            "1",
            "--cell",
            "Haushalt!E1",
            "--text",
            "x",
        ],
        "D1",
    );
    // The top left cell of the merge, the shared dependent and the body of the table are ordinary.
    let done = cells(
        &[&file],
        &[
            "--cell",
            "Haushalt!D1",
            "--text",
            "x",
            "--cell",
            "Haushalt!A2",
            "--number",
            "2",
            "--cell",
            "Haushalt!H2",
            "--number",
            "3",
        ],
    );
    assert_eq!(done.code, 0, "{}{}", done.out, done.err);
}

#[test]
fn an_ods_number_keeps_style_currency_note_and_picture_and_clears_saved_results() {
    let dir = Dir::new();
    let before = ods();
    let file = dir.put("h.ods", &before);
    let done = cells(&[&file], &["--cell", "Haushalt!R2C1", "--number", "650"]);
    assert_eq!(done.code, 0, "{}{}", done.out, done.err);
    assert_eq!(
        said(&done, &file, "Haushalt!R2C1"),
        "vorher=\"500,00 €\" ersetzt=1 danach=\"650\""
    );
    assert!(
        done.out.contains("Formelergebnisse entfernt=4") && done.out.contains("erst beim Öffnen"),
        "{}",
        done.out
    );
    let content = part(&file, "content.xml");
    let cell = "<table:table-cell table:style-name=\"ce1\" office:currency=\"EUR\" office:value-type=\"currency\" office:value=\"650\" calcext:value-type=\"currency\"><office:annotation><text:p>Notiz</text:p></office:annotation><text:p>650</text:p><draw:frame draw:name=\"Bild\"/></table:table-cell>";
    assert!(content.contains(cell), "{content}");
    for gone in [
        "<text:p>1000</text:p>",
        "<text:p>6000</text:p>",
        "<text:p>5000</text:p>",
        "<text:p>70</text:p>",
        "office:value=\"70\"",
    ] {
        assert!(!content.contains(gone), "{gone} still in {content}");
    }
    assert!(
        content.contains("table:formula=\"of:=[.A2]*2\""),
        "{content}"
    );
    only_changed(&before, &fs::read(&file).unwrap(), &["content.xml"]);
    assert!(read_blocks(&file).contains("Haushalt!R2C2:  [formula: of:=[.A2]*2]"));
}

#[test]
fn repeated_and_missing_ods_rows_and_cells_are_split_and_padded() {
    let dir = Dir::new();
    let file = dir.put("h.ods", &ods());
    let done = cells(
        &[&file],
        &[
            "--cell",
            "Haushalt!C5",
            "--text",
            " zwei\nZeilen  und\tTab",
            "--cell",
            "Haushalt!T3",
            "--number",
            "20",
            "--cell",
            "Haushalt!A100000",
            "--number",
            "1",
            "--cell",
            "'Jahr 2026'!C5",
            "--formula",
            "=SUM([.A1:.A2];[$Haushalt.A2])",
        ],
    );
    assert_eq!(done.code, 0, "{}{}", done.out, done.err);
    let content = part(&file, "content.xml");
    let split = "<table:table-row table:style-name=\"ro1\" table:number-rows-repeated=\"1\"><table:table-cell table:style-name=\"ce2\" table:number-columns-repeated=\"2\"/><table:table-cell table:style-name=\"ce2\" office:value-type=\"string\" calcext:value-type=\"string\"><text:p><text:s/>zwei</text:p><text:p>Zeilen <text:s text:c=\"1\"/>und<text:tab/>Tab</text:p></table:table-cell><table:table-cell table:style-name=\"ce2\" table:number-columns-repeated=\"1\"/></table:table-row>";
    assert!(content.contains(split), "{content}");
    let read = read_blocks(&file);
    for found in [
        "Haushalt!R1C1: Posten",
        "Haushalt!R2C1: 500,00 €",
        "Haushalt!R3C20: 20",
        "Haushalt!R5C3: ",
        "Haushalt!R100000C1: 1",
        "Jahr 2026!R5C3:  [formula: of:=SUM([.A1:.A2];[$Haushalt.A2])]",
    ] {
        assert!(read.contains(found), "{found} missing in {read}");
    }
    // Nothing moved: the sheet is as long as before.
    let rows: u64 = content
        .split("</table:table>")
        .next()
        .unwrap()
        .split("<table:table-row")
        .skip(1)
        .map(|row| {
            row.split('>')
                .next()
                .unwrap()
                .split_once("number-rows-repeated=\"")
                .map_or(1, |(_, rest)| {
                    rest.split('"').next().unwrap().parse().unwrap()
                })
        })
        .sum();
    assert_eq!(rows, 1_048_576, "{content}");
}

#[test]
fn ods_cells_that_cannot_be_changed_safely_are_refused() {
    let dir = Dir::new();
    let file = dir.put("h.ods", &ods());
    refused(&file, &["--cell", "Haushalt!C1", "--text", "x"], "B1");
    refused(
        &file,
        &["--cell", "'Jahr 2026'!B1", "--number", "1"],
        "B1:B2",
    );
    refused(
        &file,
        &["--cell", "'Jahr 2026'!B2", "--number", "1"],
        "B1:B2",
    );
    refused(
        &file,
        &["--cell", "Haushalt!A9", "--formula", "SUM(A1:A2)"],
        "of:=",
    );
    refused(
        &file,
        &["--cell", "Haushalt!A9", "--formula", "of:=SUM([.A1],[.A2])"],
        "of:=",
    );
    refused(
        &file,
        &["--cell", "Fehlt!A1", "--text", "x"],
        "Haushalt, Jahr 2026",
    );
    // Function names with digits are no cell references.
    let done = cells(
        &[&file],
        &[
            "--cell",
            "Haushalt!A9",
            "--formula",
            "of:=LOG10([.A2])+ATAN2(1;2)",
        ],
    );
    assert_eq!(done.code, 0, "{}{}", done.out, done.err);
}

#[test]
fn count_only_shows_what_the_cells_hold_and_changes_nothing() {
    let dir = Dir::new();
    for (name, bytes, cell, holds) in [
        (
            "h.xlsx",
            xlsx(Book::default()),
            "Haushalt!B4",
            "620 [saved value; formula: SUM(B1:B2)]",
        ),
        ("h.ods", ods(), "Haushalt!B2", "1000 [formula: of:=[.A2]*2]"),
        ("e.ods", ods(), "Haushalt!Z999", ""),
        ("e.xlsx", xlsx(Book::default()), "Haushalt!Z999", ""),
    ] {
        let file = dir.put(name, &bytes);
        let done = cells(&[&file], &["--cell", cell, "--count-only"]);
        assert_eq!(done.code, 0, "{}{}", done.out, done.err);
        assert_eq!(said(&done, &file, cell), format!("vorher={holds:?}"));
        assert_eq!(
            done.out.lines().last().unwrap(),
            "Summe: Dateien=1 Zellen=1 Fehler=0"
        );
        assert_eq!(fs::read(&file).unwrap(), bytes, "{name}");
    }
    assert_eq!(dir.names().len(), 4);
}

#[test]
fn bad_cell_calls_are_refused_before_any_file_is_touched() {
    let dir = Dir::new();
    let before = xlsx(Book::default());
    let file = dir.put("h.xlsx", &before);
    let calls: &[&[&str]] = &[
        &["--cell", "Haushalt!B1"],
        &["--cell"],
        &["--text", "x"],
        &["--cell", "Haushalt!B1", "--text", "a", "--number", "1"],
        &[
            "--cell",
            "Haushalt!B1",
            "--cell",
            "Haushalt!B2",
            "--text",
            "a",
        ],
        &["--cell", "B1", "--text", "a"],
        &["--cell", "Haushalt!1B", "--text", "a"],
        &["--cell", "Haushalt!A0", "--text", "a"],
        &["--cell", "Haushalt!XFE1", "--text", "a"],
        &["--cell", "Haushalt!A1048577", "--text", "a"],
        &["--cell", "Haushalt!B1", "--number", "1,5"],
        &["--cell", "Haushalt!B1", "--number", "inf"],
        &["--cell", "Haushalt!B1", "--number", "NaN"],
        &["--cell", "Haushalt!B1", "--number", ""],
        &["--cell", "Haushalt!B1", "--formula", "="],
        &["--cell", "Haushalt!B1", "--text", "a\u{1}"],
        &[
            "--cell",
            "Haushalt!B1",
            "--text",
            "a",
            "--search",
            "b",
            "--replace",
            "c",
        ],
        &["--cell", "Haushalt!B1", "--text", "a", "--whole-paragraph"],
        &[
            "--cell",
            "Haushalt!B1",
            "--text",
            "a",
            "--cell",
            "Haushalt!R1C2",
            "--text",
            "b",
        ],
    ];
    for rest in calls {
        let done = cells(&[&file], rest);
        assert_eq!(done.code, 2, "{rest:?}: {}{}", done.out, done.err);
        assert!(done.err.contains("replace"), "{rest:?}: {}", done.err);
        assert!(
            !done.err.contains("Unbekannte Option"),
            "{rest:?}: {}",
            done.err
        );
    }
    assert_eq!(fs::read(&file).unwrap(), before);
}

#[test]
fn search_is_for_text_documents_and_cell_for_spreadsheets() {
    let dir = Dir::new();
    for (name, bytes) in [("h.xlsx", xlsx(Book::default())), ("h.ods", ods())] {
        let file = dir.put(name, &bytes);
        refused(&file, &["--search", "Miete", "--replace", "x"], "--cell");
    }
    for (name, bytes) in [
        ("a.docx", docx(&para(&[run_of(OLD)]))),
        ("a.odt", odt("<text:p>a</text:p>")),
    ] {
        let file = dir.put(name, &bytes);
        refused(&file, &["--cell", "Haushalt!A1", "--text", "x"], "--search");
    }
    assert!(run(&["replace", "--help"]).out.contains("--cell"));
    assert!(run(&["--help"]).out.contains("--cell"));
}

#[test]
fn signed_and_macro_spreadsheets_are_refused_unchanged() {
    let dir = Dir::new();
    let signed = |name| Book {
        extra: vec![(name, "<x/>".to_string())],
        ..Book::default()
    };
    for (name, bytes, why) in [
        (
            "s.xlsx",
            xlsx(signed("_xmlsignatures/sig1.xml")),
            "signiert",
        ),
        ("m.xlsx", xlsx(signed("xl/vbaProject.bin")), "Makros"),
        (
            "s.ods",
            ods_with(TABLES, &[("META-INF/documentsignatures.xml", "<s/>")]),
            "signiert",
        ),
        (
            "m.ods",
            ods_with(TABLES, &[("Basic/Standard/Module1.xml", "<m/>")]),
            "Makros",
        ),
    ] {
        let file = dir.put(name, &bytes);
        refused(&file, &["--cell", "Haushalt!A1", "--text", "x"], why);
    }
}

#[test]
fn an_ods_that_never_had_a_formula_declares_the_formula_namespace_when_it_gets_one() {
    let dir = Dir::new();
    let content = format!(
        "<office:document-content {OPEN}><office:body><office:spreadsheet><table:table table:name=\"Blatt\"><table:table-row><table:table-cell/></table:table-row></table:table></office:spreadsheet></office:body></office:document-content>"
    );
    let file = dir.put(
        "a.ods",
        &package(&[("content.xml", content.as_bytes(), false)]),
    );
    let done = cells(&[&file], &["--cell", "Blatt!A1", "--formula", "of:=1+1"]);
    assert_eq!(done.code, 0, "{}{}", done.out, done.err);
    let now = part(&file, "content.xml");
    assert!(
        now.starts_with(
            "<office:document-content xmlns:of=\"urn:oasis:names:tc:opendocument:xmlns:of:1.2\" "
        ),
        "{now}"
    );
}

#[test]
fn a_book_whose_only_formula_is_overwritten_promises_no_later_results() {
    let dir = Dir::new();
    let file = dir.put(
        "a.xlsx",
        &xlsx(Book {
            year: "<sheetData/>".into(),
            ..Book::default()
        }),
    );
    let done = cells(&[&file], &["--cell", "Haushalt!B4", "--number", "1"]);
    assert_eq!(done.code, 0, "{}{}", done.out, done.err);
    assert!(!done.out.contains("Formel"), "{}", done.out);
}

// ---- create ----

fn create(target: &Path, spec: &str) -> Run {
    let mut child = Command::new(env!("CARGO_BIN_EXE_lumen-document"))
        .arg("create")
        .arg(target)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    // The program may end before it has read everything.
    let _ = child.stdin.take().unwrap().write_all(spec.as_bytes());
    finished(child.wait_with_output().unwrap())
}

/// The invoices in both notations; `{sum}` and `{over}` are the formulas of the file's kind.
fn invoices(kind: &str) -> String {
    let (sum, over) = match kind {
        "xlsx" => ("SUM(C2:C3)", "Rechnungen!C4*2"),
        _ => ("of:=SUM([.C2:.C3])", "of:=[$Rechnungen.C4]*2"),
    };
    format!(
        r#"{{"sheets": [
          {{"name": "Rechnungen", "header": true, "columns": ["text", "date", "EUR", "integer"], "rows": [
            ["Nummer", "Datum", "Betrag", "Stück"],
            ["R-2026-001 Beispielhandel Nord & Söhne", {{"date": "2026-01-31"}}, 1234.5, 3],
            ["R-2026-002", {{"date": "2026-02-28"}}, 65, null, true],
            ["Summe", null, {{"formula": "{sum}"}}]
          ]}},
          {{"name": "Über <\"uns\">", "rows": [[{{"formula": "{over}"}}, "  zwei  Leerzeichen\nneue Zeile"]]}}
        ]}}"#
    )
}

#[test]
fn a_table_is_created_read_by_blocks_and_changed_by_replace() {
    for kind in ["xlsx", "ods"] {
        let dir = Dir::new();
        let file = dir.0.join(format!("neu.{kind}"));
        let done = create(&file, &invoices(kind));
        assert_eq!(done.code, 0, "{}{}", done.out, done.err);
        let range = if kind == "ods" { "R1C1:R4C5" } else { "A1:E4" };
        assert_eq!(
            line(&done, &file),
            format!(
                "Rechnungen: Bereich={range} geschrieben=14 danach=14 (Text=7 Zahl=3 Wahrheitswert=1 Datum=2 Formel=1)"
            )
        );
        assert!(done.out.contains("ohne=2"), "{}", done.out);
        assert!(
            done.out
                .contains("Summe: Dateien=1 angelegt=1 Blätter=2 Zellen=16 Fehler=0"),
            "{}",
            done.out
        );
        assert_eq!(dir.names(), [format!("neu.{kind}")]);
        let read = read_blocks(&file);
        let expected: &[&str] = if kind == "ods" {
            &[
                "Rechnungen!R2C2: 31.01.2026",
                "Rechnungen!R2C3: 1234.5",
                "Rechnungen!R3C5: TRUE",
                "Rechnungen!R4C3:  [formula: of:=SUM([.C2:.C3])]",
                "R1C1:  [formula: of:=[$Rechnungen.C4]*2]",
                "Leerzeichen neue Zeile",
            ]
        } else {
            &[
                "Rechnungen!B2: 46053",
                "Rechnungen!C2: 1234.5",
                "Rechnungen!E3: 1",
                "Rechnungen!C4: [formula; no saved value] SUM(C2:C3)",
                "A1: [formula; no saved value] Rechnungen!C4*2",
                "zwei  Leerzeichen\\nneue Zeile",
            ]
        };
        for text in expected {
            // `blocks` prints JSON lines.
            let text = text.replace('"', "\\\"");
            assert!(read.contains(&text), "{text} missing in {read}");
        }

        let changed = cells(
            &[&file],
            &[
                "--cell",
                "Rechnungen!C2",
                "--number",
                "2000",
                "--cell",
                "Rechnungen!C5",
                "--number",
                "7",
                "--cell",
                "Über <\"uns\">!B1",
                "--text",
                "neu",
            ],
        );
        assert_eq!(changed.code, 0, "{}{}", changed.out, changed.err);
        let read = read_blocks(&file);
        assert!(read.contains("2000") && read.contains("neu"), "{read}");
    }
}

#[test]
fn the_package_carries_the_little_form_a_table_needs() {
    let dir = Dir::new();
    let (xlsx, ods) = (dir.0.join("a.xlsx"), dir.0.join("a.ods"));
    for (file, kind) in [(&xlsx, "xlsx"), (&ods, "ods")] {
        assert_eq!(create(file, &invoices(kind)).code, 0);
    }
    let sheet = part(&xlsx, "xl/worksheets/sheet1.xml");
    let styles = part(&xlsx, "xl/styles.xml");
    // A column carries its format, so that cells added later take it, and is as wide as its content.
    let width = |column: u32| -> f64 {
        let at = format!("<col min=\"{column}\" max=\"{column}\" width=\"");
        let from = sheet.split_once(&at).unwrap().1;
        from.split_once('"').unwrap().0.parse().unwrap()
    };
    assert!(width(1) > 35.0 && width(4) < 12.0, "{sheet}");
    assert!(
        styles.contains("<b/>") && styles.contains("#,##0.00 &quot;EUR&quot;"),
        "{styles}"
    );
    assert!(styles.contains("dd.mm.yyyy"), "{styles}");
    let workbook = part(&xlsx, "xl/workbook.xml");
    assert!(workbook.contains("fullCalcOnLoad=\"1\""), "{workbook}");
    let types = part(&xlsx, "[Content_Types].xml");
    for name in [
        "/xl/workbook.xml",
        "/xl/styles.xml",
        "/xl/worksheets/sheet2.xml",
    ] {
        assert!(types.contains(name), "{types}");
    }

    let first = entries(&fs::read(&ods).unwrap()).remove(0);
    assert_eq!(
        (first.0.as_str(), first.1),
        ("mimetype", CompressionMethod::Stored)
    );
    assert_eq!(first.2, b"application/vnd.oasis.opendocument.spreadsheet");
    assert!(part(&ods, "META-INF/manifest.xml").contains("content.xml"));
    let content = part(&ods, "content.xml");
    for text in [
        "xmlns:of=",
        "fo:font-weight=\"bold\"",
        "<number:currency-symbol>EUR</number:currency-symbol>",
        "table:default-cell-style-name=\"EUR\"",
        "office:value-type=\"currency\" office:currency=\"EUR\" office:value=\"1234.5\"",
        "office:value-type=\"date\" office:date-value=\"2026-01-31\"",
        "office:value-type=\"boolean\" office:boolean-value=\"true\"",
    ] {
        assert!(content.contains(text), "{text} missing in {content}");
    }
}

#[test]
fn given_formula_results_are_saved_and_said_to_be_unchecked() {
    let spec = r#"{"sheets": [{"name": "A", "columns": ["EUR"], "rows": [
        [5],
        [{"formula": "SUM(A1)", "result": 7.5}],
        [{"formula": "UPPER(\"x\")", "result": "X"}],
        [{"formula": "1>0", "result": true}],
        [{"formula": "TODAY()", "result": {"date": "2026-01-31"}}]]}]}"#;
    let dir = Dir::new();
    for kind in ["xlsx", "ods"] {
        let file = dir.0.join(format!("a.{kind}"));
        // In .ods a cell stands in square brackets.
        let spec = match kind {
            "xlsx" => spec.to_string(),
            _ => spec.replace("SUM(A1)", "SUM([.A1])"),
        };
        let done = create(&file, &spec);
        assert_eq!(done.code, 0, "{}{}", done.out, done.err);
        assert!(
            done.out
                .contains("übernommen=4 (nicht nachgerechnet) ohne=0"),
            "{}",
            done.out
        );
        let (name, expected): (&str, &[&str]) = if kind == "xlsx" {
            (
                "xl/worksheets/sheet1.xml",
                &[
                    "<f>SUM(A1)</f><v>7.5</v>",
                    "t=\"str\"><f>UPPER(&quot;x&quot;)</f><v>X</v>",
                    "t=\"b\"><f>1&gt;0</f><v>1</v>",
                    "<f>TODAY()</f><v>46053</v>",
                ],
            )
        } else {
            (
                "content.xml",
                &[
                    "table:formula=\"of:=SUM([.A1])\" office:value-type=\"currency\" office:currency=\"EUR\" office:value=\"7.5\"",
                    "office:value-type=\"string\"><text:p>X</text:p>",
                    "office:boolean-value=\"true\"",
                    "office:date-value=\"2026-01-31\"",
                ],
            )
        };
        let content = part(&file, name);
        for text in expected {
            assert!(content.contains(text), "{text} missing in {content}");
        }
    }
}

#[test]
fn text_that_looks_like_an_amount_stays_text_and_the_receipt_points_at_it() {
    let dir = Dir::new();
    let file = dir.0.join("a.xlsx");
    let done = create(
        &file,
        r#"{"sheets": [{"name": "A", "header": true, "columns": ["EUR"], "rows": [["Betrag 2026"], [1], ["4.123,45"], ["offen"]]}]}"#,
    );
    assert_eq!(done.code, 0, "{}{}", done.out, done.err);
    assert!(
        done.out.contains("(Text=3 Zahl=1)")
            && done.out.contains(
                "Hinweis: A: Text mit Ziffern in Spalte mit Zahlen- oder Datumsformat: A3;"
            ),
        "{}",
        done.out
    );
}

#[test]
fn an_existing_file_is_never_overwritten_and_nothing_is_left_behind() {
    let dir = Dir::new();
    let spec = invoices("xlsx");
    let held = dir.put("a.xlsx", b"mine");
    let done = create(&held, &spec);
    assert_eq!(done.code, 1, "{}{}", done.out, done.err);
    assert_eq!(
        line(&done, &held),
        "Fehler: Die Datei ist schon vorhanden und wird nicht überschrieben. (keine Datei angelegt)"
    );
    assert_eq!(fs::read(&held).unwrap(), b"mine");
    let link = dir.0.join("l.xlsx");
    std::os::unix::fs::symlink(dir.0.join("nirgends"), &link).unwrap();
    assert_eq!(create(&link, &spec).code, 1);
    assert_eq!(create(&dir.0.join("fehlt/a.xlsx"), &spec).code, 1);
    assert_eq!(dir.names(), ["a.xlsx", "l.xlsx"]);
    // A new file has the rights any new file of the user gets.
    let new = dir.0.join("b.xlsx");
    assert_eq!(create(&new, &spec).code, 0);
    let mode = |path: &Path| fs::metadata(path).unwrap().permissions().mode();
    assert_eq!(mode(&new), mode(&held));
}

#[test]
fn wrong_requests_name_the_place_and_create_nothing() {
    let sheet = |inner: &str| format!(r#"{{"sheets": [{{"name": "A", {inner}}}]}}"#);
    let cell = |cell: &str| sheet(&format!(r#""rows": [[1, {cell}]]"#));
    let named = |name: &str| format!(r#"{{"sheets": [{{"name": "{name}", "rows": []}}]}}"#);
    let cases = [
        ("{".to_string(), "JSON"),
        (r#"{"sheets": []}"#.into(), "mindestens ein Blatt"),
        (r#"{"sheet": []}"#.into(), "„sheet“"),
        (sheet(r#""colums": []"#), "„colums“"),
        (sheet(r#""rows": [1]"#), "A: Zeile 1"),
        (sheet(r#""columns": ["euro"], "rows": []"#), "„euro“"),
        (
            cell(r#"{"formual": "A1"}"#),
            "A!B1: Unbekannter Schlüssel „formual“",
        ),
        (cell(r#"{"result": 1}"#), "formula"),
        (cell(r#"[1]"#), "A!B1:"),
        (cell(r#"{"date": "2026-02-30"}"#), "Kein Datum"),
        (cell(r#"{"date": "31.01.2026"}"#), "Kein Datum"),
        (cell(r#"{"date": "1900-02-28"}"#), "01.03.1900"),
        (cell(r#"{"formula": "of:=[.A1]"}"#), "Schreibweise"),
        (
            cell(r#"{"formula": "A1", "result": {"formula": "A1"}}"#),
            "„formula“",
        ),
        (cell(r#""\u0001""#), "Steuerzeichen"),
        (named(&"x".repeat(32)), "31 Zeichen"),
        (named("a/b"), "Blattname"),
        (named("'a"), "Blattname"),
        (
            r#"{"sheets": [{"name": "A", "rows": []}, {"name": "a", "rows": []}]}"#.into(),
            "doppelt",
        ),
        (" ".repeat(16 * 1024 * 1024 + 1), "16 MiB"),
    ];
    let dir = Dir::new();
    let file = dir.0.join("x.xlsx");
    for (spec, why) in cases {
        let done = create(&file, &spec);
        assert_eq!(done.code, 1, "{why}: {}{}", done.out, done.err);
        let told = line(&done, &file);
        assert!(
            told.starts_with("Fehler: ") && told.contains(why),
            "{why}: {told}"
        );
        assert!(dir.names().is_empty(), "{why}: {:?}", dir.names());
    }
    // An .ods file knows dates before 1900, and an empty sheet gets a row that can be changed later.
    let old = dir.0.join("alt.ods");
    assert_eq!(create(&old, &cell(r#"{"date": "1887-05-01"}"#)).code, 0);
    let empty = dir.0.join("leer.ods");
    assert_eq!(create(&empty, &named("A")).code, 0);
    assert_eq!(
        cells(&[&empty], &["--cell", "A!B2", "--number", "1"]).code,
        0
    );

    for args in [
        vec!["create"],
        vec!["create", "a.csv"],
        vec!["create", "a.xlsx", "b.xlsx"],
        vec!["create", "--force", "a.xlsx"],
    ] {
        let done = run(&args);
        assert!(
            done.code == 2 && done.err.contains("usage: lumen-document create"),
            "{args:?}: {}",
            done.err
        );
    }
}

#[test]
fn the_help_names_reading_changing_and_creating_and_its_example_works() {
    let top = run(&["--help"]).out;
    for text in ["blocks xlsx", "replace FILE --cell", "create FILE"] {
        assert!(top.contains(text), "{text} missing in {top}");
    }
    let help = run(&["create", "--help"]);
    assert_eq!(help.code, 0, "{}", help.err);
    let example = help
        .out
        .lines()
        .find(|line| line.starts_with("{\"sheets\""))
        .unwrap();
    let dir = Dir::new();
    let done = create(&dir.0.join("beispiel.xlsx"), example);
    assert_eq!(done.code, 0, "{}{}", done.out, done.err);
}

#[test]
fn newer_functions_are_stored_the_way_the_file_format_names_them() {
    let dir = Dir::new();
    let spec = |formula: &str| {
        let formula = formula.replace('"', "\\\"");
        format!(r#"{{"sheets":[{{"name":"F","rows":[[{{"formula":"{formula}"}}]]}}]}}"#)
    };

    // Excel shows `#NAME?` for a newer function without its prefix.
    let file = dir.0.join("f.xlsx");
    let done = create(
        &file,
        &spec(
            r#"textjoin("-",TRUE(),B1)&FILTER(B1:B2,C1:C2)&"XOR("&'IFS('!A1&_xlfn.IFS(1,2)&SUM(1)"#,
        ),
    );
    assert_eq!(done.code, 0, "{}{}", done.out, done.err);
    let sheet = part(&file, "xl/worksheets/sheet1.xml");
    let stored = "<f>_xlfn.TEXTJOIN(&quot;-&quot;,TRUE(),B1)&amp;_xlfn._xlws.FILTER(B1:B2,C1:C2)&amp;\
                  &quot;XOR(&quot;&amp;'IFS('!A1&amp;_xlfn.IFS(1,2)&amp;SUM(1)</f>";
    assert!(sheet.contains(stored), "{sheet}");

    // The same way for a cell that is changed.
    let done = run(&[
        "replace",
        file.to_str().unwrap(),
        "--cell",
        "F!A2",
        "--formula",
        "XLOOKUP(1,B1:B2,C1:C2)",
    ]);
    assert_eq!(done.code, 0, "{}{}", done.out, done.err);
    assert!(part(&file, "xl/worksheets/sheet1.xml").contains("<f>_xlfn.XLOOKUP(1,"));

    // LET needs its variable names prefixed as well, which is not done here.
    let done = create(&dir.0.join("let.xlsx"), &spec("LET(x,1,x+1)"));
    assert_eq!(done.code, 1, "{}", done.out);
    assert!(done.out.contains("LET und LAMBDA"), "{}", done.out);

    let file = dir.0.join("f.ods");
    let done = create(
        &file,
        &spec(
            r#"of:=TEXTJOIN("-";TRUE();[.B1])&ifs(1;2)&COM.MICROSOFT.CONCAT([.B1])&STDEV.S([.B1])&XOR(1)&SUM(1)"#,
        ),
    );
    assert_eq!(done.code, 0, "{}{}", done.out, done.err);
    let content = part(&file, "content.xml");
    let stored = "table:formula=\"of:=COM.MICROSOFT.TEXTJOIN(&quot;-&quot;;TRUE();[.B1])&amp;\
                  COM.MICROSOFT.IFS(1;2)&amp;COM.MICROSOFT.CONCAT([.B1])&amp;\
                  COM.MICROSOFT.STDEV.S([.B1])&amp;XOR(1)&amp;SUM(1)\"";
    assert!(content.contains(stored), "{content}");
}

fn search_text(file: &Path) -> String {
    let suffix = format!(".{}", file.extension().unwrap().to_str().unwrap());
    let done = run(&["office-text", file.to_str().unwrap(), &suffix]);
    assert_eq!(done.code, 0, "{}", done.err);
    done.out
}

#[test]
fn active_page_styles_are_the_same_for_blocks_search_and_replace() {
    let dir = Dir::new();
    let body = format!(
        r#"<office:document-content {OPEN}>
        <office:automatic-styles>
          <style:style style:name="P1" style:family="paragraph" style:parent-style-name="Letter"/>
          <style:style style:name="P2" style:family="paragraph" style:master-page-name="Other"/>
        </office:automatic-styles>
        <office:body><office:text><text:h text:style-name="P1">Title</text:h>
        <text:p>Welcome</text:p></office:text></office:body></office:document-content>"#
    );
    let styles = format!(
        r#"<office:document-styles {OPEN}>
        <office:styles><style:style style:name="Letter" style:family="paragraph" style:master-page-name="Used"/></office:styles>
        <office:master-styles>
        <style:master-page style:name="Other"><style:header><text:p>Unused {OLD}</text:p></style:header></style:master-page>
        <style:master-page style:name="Used">
        <style:header><text:p>Linden<text:span>weg</text:span><text:s/>12</text:p></style:header>
        <style:header-left style:display="false"><text:p>Hidden {OLD}</text:p></style:header-left>
        <style:footer><text:p>{OLD}</text:p></style:footer></style:master-page>
        </office:master-styles></office:document-styles>"#
    );
    let file = dir.put(
        "letter.odt",
        &package(&[
            ("content.xml", body.as_bytes(), false),
            ("styles.xml", styles.as_bytes(), false),
        ]),
    );
    for address in [OLD, NEW] {
        let blocks = read_blocks(&file);
        assert!(
            blocks.contains("\"part\": \"styles.xml/header\"")
                && blocks.contains("\"part\": \"styles.xml/footer\""),
            "{blocks}"
        );
        for text in [blocks, search_text(&file)] {
            assert_eq!(text.matches(address).count(), 2, "{text}");
            assert!(
                text.contains("Title")
                    && !text.contains("Unused")
                    && !text.contains("Hidden")
                    && !text.contains("Used"),
                "{text}"
            );
        }
        if address == OLD {
            assert_eq!(
                line(&replace(&[&file], OLD, NEW, &["--count-only"]), &file),
                "vorher=2"
            );
            assert_eq!(
                line(&replace(&[&file], OLD, NEW, &[]), &file),
                "vorher=2 ersetzt=2 danach=0"
            );
            assert_eq!(part(&file, "styles.xml").matches(OLD).count(), 2);
        }
    }
}

#[test]
fn default_and_explicit_page_styles_follow_the_body() {
    let dir = Dir::new();
    let first = format!(
        r#"<office:document-content {OPEN}>
        <office:automatic-styles><style:style style:family="paragraph" style:name="Break" style:master-page-name="Next"/></office:automatic-styles>
        <office:body><office:text><text:p>First page</text:p><text:p text:style-name="Break">Second page</text:p></office:text></office:body></office:document-content>"#
    );
    let styles = format!(
        r#"<office:document-styles {OPEN}><office:master-styles>
        <style:master-page style:name="Standard"><style:header><text:p>{OLD}</text:p></style:header></style:master-page>
        <style:master-page style:name="Next"><style:footer><text:p>{OLD}</text:p></style:footer></style:master-page>
        <style:master-page style:name="Last"><style:footer><text:p>Unused</text:p></style:footer></style:master-page>
        </office:master-styles></office:document-styles>"#
    );
    let file = dir.put(
        "pages.odt",
        &package(&[
            ("content.xml", first.as_bytes(), false),
            ("styles.xml", styles.as_bytes(), false),
        ]),
    );
    let text = read_blocks(&file);
    assert_eq!(text.matches(OLD).count(), 2, "{text}");
    assert!(!text.contains("Unused"));
    assert_eq!(
        line(&replace(&[&file], OLD, NEW, &[]), &file),
        "vorher=2 ersetzt=2 danach=0"
    );
}

#[test]
fn oversized_styles_are_still_refused() {
    let dir = Dir::new();
    let content = part(
        &dir.put("good.odt", &bare_odt("<text:p>Body</text:p>")),
        "content.xml",
    );
    let bytes = package(&[
        ("content.xml", content.as_bytes(), false),
        ("styles.xml", &vec![b' '; 64 * 1024 * 1024 + 1], false),
    ]);
    let file = dir.put("file.odt", &bytes);
    let read = Command::new(env!("CARGO_BIN_EXE_lumen-document"))
        .args(["blocks", "odt"])
        .arg(&dir.0)
        .stdin(fs::File::open(&file).unwrap())
        .output()
        .unwrap();
    assert!(
        !read.status.success() && String::from_utf8_lossy(&read.stdout).contains("parse_failed"),
        "{read:?}"
    );
    assert_eq!(replace(&[&file], "Body", NEW, &[]).code, 1);
    assert_eq!(fs::read(&file).unwrap(), bytes);
}

#[test]
fn word_tables_boxes_and_margins_preserve_runs_in_both_readers() {
    let dir = Dir::new();
    let split = para(&[run_of("Linden"), run_of("weg 12")]);
    let body = format!(
        "<w:document {W}><w:body><w:tbl><w:tr><w:tc>{split}</w:tc></w:tr></w:tbl><w:p><w:r><w:txbxContent>{split}</w:txbxContent></w:r></w:p></w:body></w:document>"
    );
    let header = margin("hdr", &split);
    let file = dir.put(
        "letter.docx",
        &package(&[
            ("word/document.xml", body.as_bytes(), false),
            ("word/header1.xml", header.as_bytes(), false),
            (
                "word/footnotes.xml",
                split.replace("<w:p>", &format!("<w:p {W}>")).as_bytes(),
                false,
            ),
            (
                "word/endnotes.xml",
                split.replace("<w:p>", &format!("<w:p {W}>")).as_bytes(),
                false,
            ),
            ("word/comments.xml", header.as_bytes(), false),
        ]),
    );
    for text in [read_blocks(&file), search_text(&file)] {
        assert_eq!(text.matches(OLD).count(), 5, "{text}");
    }
    assert_eq!(
        line(&replace(&[&file], OLD, NEW, &[]), &file),
        "vorher=5 ersetzt=5 danach=0"
    );
    assert!(part(&file, "word/comments.xml").contains("Linden"));
}

#[test]
fn excel_inline_rich_text_does_not_gain_spaces() {
    let dir = Dir::new();
    let file = dir.put("book.xlsx", &xlsx(Book {
        rows: r#"<row r="1"><c r="A1" t="inlineStr"><is><r><t>Linden</t></r><r><t>weg 12</t></r></is></c></row>"#,
        ..Book::default()
    }));
    assert!(read_blocks(&file).contains(OLD));
    assert!(
        cells(&[&file], &["--cell", "Haushalt!A1", "--count-only"])
            .out
            .contains(OLD)
    );
}

#[test]
fn calc_reads_cell_whitespace_notes_and_only_the_sheets_page_style() {
    let dir = Dir::new();
    let content = format!(
        r#"<office:document-content {OPEN}>
        <office:automatic-styles><style:style style:family="table" style:name="T" style:master-page-name="Report"/></office:automatic-styles>
        <office:body><office:spreadsheet><table:table table:name="Empty" table:style-name="T"/>
        <table:table table:name="Data" table:style-name="T">
        <table:table-row><table:table-cell><text:p>Lindenweg<text:s/>12</text:p><office:annotation><text:p>CellNote</text:p></office:annotation></table:table-cell></table:table-row>
        </table:table></office:spreadsheet></office:body></office:document-content>"#
    );
    let styles = format!(
        r#"<office:document-styles {OPEN}><office:master-styles>
        <style:master-page style:name="Default"><style:header><text:p>Unused</text:p></style:header></style:master-page>
        <style:master-page style:name="Report"><style:header><style:region-left><text:p>SheetHeader</text:p></style:region-left></style:header></style:master-page>
        </office:master-styles></office:document-styles>"#
    );
    let file = dir.put(
        "book.ods",
        &package(&[
            ("content.xml", content.as_bytes(), false),
            ("styles.xml", styles.as_bytes(), false),
        ]),
    );
    let text = read_blocks(&file);
    assert!(
        text.contains(OLD)
            && text.contains("CellNote")
            && text.contains("SheetHeader")
            && !text.contains("Unused"),
        "{text}"
    );
    let search = search_text(&file);
    let (first, second) = search.split_once('\u{c}').expect("two sheets");
    assert!(first.contains("Empty") && second.contains("Data") && second.contains("CellNote"));
}

#[test]
fn impress_reads_only_referenced_headers_and_footers_alongside_notes() {
    let dir = Dir::new();
    let content = format!(
        r#"<office:document-content {OPEN} xmlns:presentation="urn:oasis:names:tc:opendocument:xmlns:presentation:1.0">
        <office:body><office:presentation>
        <presentation:header-decl presentation:name="H">Heading</presentation:header-decl>
        <presentation:footer-decl presentation:name="F">Closing</presentation:footer-decl>
        <presentation:footer-decl presentation:name="G">Unused</presentation:footer-decl>
        <draw:page presentation:use-footer-name="F"><text:p>SlideTitle</text:p>
        <presentation:notes presentation:use-header-name="H"><text:p>About this slide</text:p></presentation:notes></draw:page>
        </office:presentation></office:body></office:document-content>"#
    );
    let file = dir.put(
        "slides.odp",
        &package(&[("content.xml", content.as_bytes(), false)]),
    );
    let text = read_blocks(&file);
    assert!(
        text.contains("Heading")
            && text.contains("Closing")
            && text.contains("About this slide")
            && !text.contains("Unused"),
        "{text}"
    );
}

#[test]
fn powerpoint_follows_the_notes_link_of_the_actual_slide() {
    let dir = Dir::new();
    let file = dir.put("slides.pptx", &package(&[
        ("ppt/slides/slide1.xml", b"<slide><p><t>Title</t></p></slide>", false),
        ("ppt/slides/_rels/slide1.xml.rels", br#"<Relationships><Relationship Id="r1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide" Target="../notesSlides/notesSlide2.xml"/></Relationships>"#, false),
        ("ppt/notesSlides/notesSlide2.xml", b"<notes><p><t>About this slide</t></p></notes>", false),
        ("ppt/notesSlides/notesSlide1.xml", b"<notes><p><t>Unused</t></p></notes>", false),
    ]));
    let text = read_blocks(&file);
    assert!(
        text.contains("About this slide") && !text.contains("Unused"),
        "{text}"
    );
    let search = search_text(&file);
    assert_eq!(search.matches("Folie 1").count(), 1);
    assert!(search.contains("About this slide") && !search.contains("Unused"));
}

#[test]
fn a_textbox_does_not_split_a_match_in_the_surrounding_word_paragraph() {
    let dir = Dir::new();
    let body = format!(
        "<w:p>{}<w:r><w:txbxContent>{}</w:txbxContent></w:r>{}</w:p>",
        run_of("Linden"),
        para(&[run_of("Box text")]),
        run_of("weg 12")
    );
    let file = dir.put("box.docx", &bare_docx(&body));
    assert_eq!(
        line(&replace(&[&file], OLD, NEW, &["--count-only"]), &file),
        "vorher=1"
    );
    let text = read_blocks(&file);
    assert!(
        text.contains(OLD) && text.matches("Box text").count() == 1,
        "{text}"
    );
}

#[test]
fn plain_windows_text_preserves_every_other_byte_and_counts_the_written_copy() {
    let dir = Dir::new();
    let original = b"\x93M\xfcller\x94;\x80\r\n\tM\xfcller \rM\xfcller\n\x81";
    let file = dir.put("prices.csv", original);
    let count = run(&[
        "replace",
        file.to_str().unwrap(),
        "--search",
        "Müller",
        "--count-only",
    ]);
    assert_eq!(line(&count, &file), "vorher=3");
    assert_eq!(fs::read(&file).unwrap(), original);
    let report = replace(&[&file], "Müller", "Müller – Büro", &["--whole-paragraph"]);
    assert_eq!(line(&report, &file), "vorher=2 ersetzt=2 danach=0");
    assert_eq!(
        fs::read(&file).unwrap(),
        b"\x93M\xfcller\x94;\x80\r\n\tM\xfcller \x96 B\xfcro \rM\xfcller \x96 B\xfcro\n\x81"
    );
    let report = replace(&[&file], "Müller", "Müller €", &[]);
    assert_eq!(line(&report, &file), "vorher=3 ersetzt=3 danach=3");
    assert_eq!(fs::read(&file).unwrap(), b"\x93M\xfcller \x80\x94;\x80\r\n\tM\xfcller \x80 \x96 B\xfcro \rM\xfcller \x80 \x96 B\xfcro\n\x81");
}

#[test]
fn plain_utf8_keeps_the_bom_and_line_endings_and_latin1_stays_latin1() {
    let dir = Dir::new();
    for (name, original, expected) in [
        (
            "note.md",
            "Grün\r\nÄpfel".as_bytes(),
            "Blüht\r\nÄpfel".as_bytes(),
        ),
        (
            "note.TXT",
            "\u{feff}Grün\n".as_bytes(),
            "\u{feff}Blüht\n".as_bytes(),
        ),
        (
            "log.txt",
            &b"Gr\xfcn\r\n\xe9\r"[..],
            &b"Bl\xfcht\r\n\xe9\r"[..],
        ),
    ] {
        let file = dir.put(name, original);
        assert_eq!(
            line(
                &replace(&[&file], "Grün", "Blüht", &["--whole-paragraph"]),
                &file
            ),
            "vorher=1 ersetzt=1 danach=0"
        );
        assert_eq!(fs::read(&file).unwrap(), expected);
    }
}

#[test]
fn plain_text_never_loses_bytes_when_the_replacement_does_not_fit() {
    let dir = Dir::new();
    for original in [b"\x93Gr\xfcn\x94".as_slice(), b"Gr\xfcn"] {
        let file = dir.put("text.txt", original);
        let before = fs::metadata(&file).unwrap().ino();
        let refused = replace(&[&file], "Grün", "東京", &[]);
        assert!(
            refused.code == 1 && refused.out.contains("Zeichensatz"),
            "{}",
            refused.out
        );
        assert_eq!(
            line(&replace(&[&file], "absent", "東京", &[]), &file),
            "vorher=0 ersetzt=0 danach=0"
        );
        assert_eq!(fs::metadata(&file).unwrap().ino(), before);
        assert_eq!(fs::read(&file).unwrap(), original);
    }
    assert_eq!(dir.names(), ["text.txt"]);
}

#[test]
fn plain_whole_lines_keep_nonbreaking_spaces_around_a_match() {
    let dir = Dir::new();
    for (name, content, expected) in [
        (
            "raw.txt",
            "\u{a0}Grün\u{2003}\n".as_bytes(),
            "\u{a0}Gelb\u{2003}\n".as_bytes(),
        ),
        ("old.txt", &b"\xa0Gr\xfcn\xa0\r"[..], &b"\xa0Gelb\xa0\r"[..]),
    ] {
        let file = dir.put(name, content);
        assert_eq!(
            line(
                &replace(&[&file], "Grün", "Gelb", &["--whole-paragraph"]),
                &file
            ),
            "vorher=1 ersetzt=1 danach=0"
        );
        assert_eq!(fs::read(&file).unwrap(), expected);
    }
}

// ---- reading shows what is there and nothing else ----

fn open_parts(dir: &Dir, name: &str, body: &str, masters: &str, automatic: &str) -> PathBuf {
    let extra = "xmlns:presentation=\"urn:oasis:names:tc:opendocument:xmlns:presentation:1.0\" xmlns:loext=\"urn:org:documentfoundation:names:experimental:office:xmlns:loext:1.0\"";
    let content = format!(
        "<office:document-content {OPEN} {extra}><office:automatic-styles>{automatic}</office:automatic-styles><office:body>{body}</office:body></office:document-content>"
    );
    let styles = format!(
        "<office:document-styles {OPEN} {extra}><office:master-styles>{masters}</office:master-styles></office:document-styles>"
    );
    dir.put(
        name,
        &package(&[
            ("content.xml", content.as_bytes(), false),
            ("styles.xml", styles.as_bytes(), false),
        ]),
    )
}

fn counted(file: &Path, search: &str) -> String {
    line(&replace(&[file], search, NEW, &["--count-only"]), file)
}

#[test]
fn powerpoint_keeps_a_word_split_over_runs_together() {
    let dir = Dir::new();
    let file = dir.put("split.pptx", &package(&[(
        "ppt/slides/slide1.xml",
        b"<a:sld xmlns:a=\"a\"><a:p><a:pPr><a:tabLst><a:tab/></a:tabLst></a:pPr><a:r><a:t>Linden</a:t></a:r><a:r><a:t>weg</a:t></a:r><a:br/><a:r><a:t>Berlin</a:t></a:r></a:p></a:sld>",
        false,
    )]));
    assert!(search_text(&file).contains("Lindenweg\nBerlin"));
    let text = read_blocks(&file);
    assert!(text.contains(r"Lindenweg\nBerlin"), "{text}");
}

#[test]
fn title_fields_are_text_and_only_drawing_titles_are_not() {
    let dir = Dir::new();
    let body = r#"<office:text><text:h>Kopf <text:title>Mietvertrag</text:title></text:h><text:p>Betreff: <text:title>Mietvertrag Lindenweg</text:title> Ende<draw:custom-shape><svg:title>Zierde</svg:title><svg:desc>Zierde</svg:desc></draw:custom-shape></text:p></office:text>"#;
    let masters = r#"<style:master-page style:name="Standard"><style:header><text:p><text:title>Titel im Kopf</text:title></text:p></style:header></style:master-page>"#;
    let file = open_parts(&dir, "title.odt", body, masters, "");
    for text in [read_blocks(&file), search_text(&file)] {
        assert!(
            text.contains("Betreff: Mietvertrag Lindenweg Ende")
                && text.contains("Kopf Mietvertrag")
                && text.contains("Titel im Kopf")
                && !text.contains("Zierde"),
            "{text}"
        );
    }
    let sheet = r#"<office:spreadsheet><table:table table:name="T"><table:table-row><table:table-cell><text:p><text:title>Zellentitel</text:title></text:p></table:table-cell></table:table-row></table:table></office:spreadsheet>"#;
    let file = open_parts(&dir, "title.ods", sheet, "", "");
    assert!(read_blocks(&file).contains("Zellentitel"));
}

#[test]
fn comments_are_read_as_notes_and_never_replaced() {
    let dir = Dir::new();
    let body = r#"<office:text><text:p>Vor<office:annotation><dc:creator>Bea</dc:creator><dc:date>2026-05-04T10:00:00</dc:date><text:p>Hausnummer</text:p></office:annotation> nach</text:p><text:p>Zwei</text:p></office:text>"#;
    let file = open_parts(&dir, "note.odt", body, "", "");
    let text = read_blocks(&file);
    assert!(
        text.contains("Paragraph 1: Vor nach")
            && text.contains("Paragraph 2: Zwei")
            && text.contains("Note 1: Hausnummer (Bea, 2026-05-04T10:00:00)"),
        "{text}"
    );
    assert_eq!(counted(&file, "Hausnummer"), "vorher=0");
    let slide = r#"<office:presentation><draw:page><office:annotation><text:p>Hausnummer</text:p></office:annotation><draw:frame><draw:text-box><text:p>Titel</text:p></draw:text-box></draw:frame></draw:page></office:presentation>"#;
    let file = open_parts(&dir, "note.odp", slide, "", "");
    let text = read_blocks(&file);
    assert!(
        text.contains(r"Slide 1 · Notes\nHausnummer") && text.contains(r"Slide 1\nTitel"),
        "{text}"
    );
    assert!(search_text(&file).contains("Hausnummer"));
}

#[test]
fn a_following_page_style_counts_without_saved_page_breaks() {
    let dir = Dir::new();
    let masters = format!(
        r#"<style:master-page style:name="Standard"><style:header><text:p>Folgekopf {OLD}</text:p></style:header></style:master-page>
        <style:master-page style:name="First" style:next-style-name="Standard"><style:header><text:p>Erstkopf {OLD}</text:p></style:header></style:master-page>
        <style:master-page style:name="Loop" style:next-style-name="Loop"><style:header><text:p>Niemand {OLD}</text:p></style:header></style:master-page>"#
    );
    let automatic =
        r#"<style:style style:name="P1" style:family="paragraph" style:master-page-name="First"/>"#;
    let body = r#"<office:text><text:p text:style-name="P1">Langer Brief</text:p><text:p>Ende</text:p></office:text>"#;
    let file = open_parts(&dir, "long.odt", body, &masters, automatic);
    for text in [read_blocks(&file), search_text(&file)] {
        assert!(
            text.contains("Erstkopf") && text.contains("Folgekopf") && !text.contains("Niemand"),
            "{text}"
        );
    }
    assert_eq!(
        line(&replace(&[&file], OLD, NEW, &[]), &file),
        "vorher=2 ersetzt=2 danach=0"
    );
    assert_eq!(part(&file, "styles.xml").matches(OLD).count(), 1);
}

#[test]
fn the_first_page_header_of_the_libreoffice_extension_is_read_and_replaced() {
    let dir = Dir::new();
    let masters = format!(
        r#"<style:master-page style:name="Standard"><style:header><text:p>{OLD}</text:p></style:header><loext:header-first><text:p>Briefkopf {OLD}</text:p></loext:header-first><loext:footer-first><text:p>Brieffuss {OLD}</text:p></loext:footer-first></style:master-page>"#
    );
    let file = open_parts(
        &dir,
        "first.odt",
        "<office:text><text:p>Text</text:p></office:text>",
        &masters,
        "",
    );
    let text = read_blocks(&file);
    assert!(
        text.contains("Briefkopf") && text.contains("Brieffuss"),
        "{text}"
    );
    assert_eq!(
        line(&replace(&[&file], OLD, NEW, &[]), &file),
        "vorher=3 ersetzt=3 danach=0"
    );
}

#[test]
fn calc_header_placeholders_are_not_text() {
    let dir = Dir::new();
    let masters = r#"<style:master-page style:name="Default"><style:header><text:p><text:sheet-name>???</text:sheet-name></text:p><text:p><text:title>???</text:title></text:p></style:header><style:footer><text:p>Page <text:page-number>1</text:page-number></text:p></style:footer></style:master-page>"#;
    let body = r#"<office:spreadsheet><table:table table:name="T"><table:table-row><table:table-cell><text:p>Wert</text:p></table:table-cell></table:table-row></table:table></office:spreadsheet>"#;
    let file = open_parts(&dir, "default.ods", body, masters, "");
    for text in [read_blocks(&file), search_text(&file)] {
        assert!(text.contains("Page 1") && !text.contains("???"), "{text}");
    }
}

#[test]
fn a_switched_off_slide_footer_is_not_read() {
    let dir = Dir::new();
    let automatic = r#"<style:style style:name="off" style:family="drawing-page"><style:drawing-page-properties presentation:display-footer="false" presentation:display-header="false"/></style:style><style:style style:name="on" style:family="drawing-page"><style:drawing-page-properties presentation:display-footer="true"/></style:style>"#;
    let body = r#"<office:presentation><presentation:header-decl presentation:name="H">Kopftext</presentation:header-decl><presentation:footer-decl presentation:name="F">Verborgen</presentation:footer-decl><presentation:footer-decl presentation:name="G">Sichtbar</presentation:footer-decl>
        <draw:page draw:style-name="off" presentation:use-footer-name="F"><text:p>Eins</text:p><presentation:notes draw:style-name="off" presentation:use-header-name="H"><text:p>Notiz</text:p></presentation:notes></draw:page>
        <draw:page draw:style-name="on" presentation:use-footer-name="G"><text:p>Zwei</text:p></draw:page></office:presentation>"#;
    let file = open_parts(&dir, "off.odp", body, "", automatic);
    for text in [read_blocks(&file), search_text(&file)] {
        assert!(
            text.contains("Sichtbar")
                && text.contains("Notiz")
                && !text.contains("Verborgen")
                && !text.contains("Kopftext"),
            "{text}"
        );
    }
}

/// A second entry of the same name: written under a placeholder and renamed in the archive's bytes.
fn twice(parts: &[(&str, &[u8], bool)], name: &str) -> Vec<u8> {
    let other = format!("{}~", &name[..name.len() - 1]);
    let mut all = parts.to_vec();
    let copy = parts.iter().find(|p| p.0 == name).unwrap().1;
    all.push((&other, copy, false));
    let mut bytes = package(&all);
    for i in 0..=bytes.len() - name.len() {
        if &bytes[i..i + name.len()] == other.as_bytes() {
            bytes[i..i + name.len()].copy_from_slice(name.as_bytes());
        }
    }
    bytes
}

#[test]
fn a_damaged_extra_part_costs_only_its_own_text_and_nothing_is_written() {
    let dir = Dir::new();
    let content = part(
        &dir.put("good.odt", &bare_odt("<text:p>Body</text:p>")),
        "content.xml",
    );
    let odt = |styles: &[u8]| {
        package(&[
            ("content.xml", content.as_bytes(), false),
            ("styles.xml", styles, false),
        ])
    };
    for bytes in [
        odt(b"not XML"),
        odt(b""),
        odt(b"<!DOCTYPE a [<!ENTITY b 'c'>]><a/>"),
    ] {
        let file = dir.put("file.odt", &bytes);
        assert!(read_blocks(&file).contains("Body"));
        assert!(search_text(&file).contains("Body"));
        assert_eq!(replace(&[&file], "Body", NEW, &[]).code, 1);
        assert_eq!(fs::read(&file).unwrap(), bytes);
    }
    let word = format!(
        "<w:document {W}><w:body><w:p><w:r><w:t>Body</w:t></w:r></w:p></w:body></w:document>"
    );
    for (name, bytes) in [
        (
            "twice.odt",
            twice(&[("content.xml", content.as_bytes(), false)], "content.xml"),
        ),
        (
            "twice.docx",
            twice(
                &[("word/document.xml", word.as_bytes(), false)],
                "word/document.xml",
            ),
        ),
    ] {
        let file = dir.put(name, &bytes);
        assert!(read_blocks(&file).contains("Body"), "{name}");
        assert!(search_text(&file).contains("Body"), "{name}");
        let done = replace(&[&file], "Body", NEW, &[]);
        assert_eq!(done.code, 1, "{name}: {}", done.out);
        assert_eq!(fs::read(&file).unwrap(), bytes);
    }
    // A damaged running head of a Word file costs only itself.
    for header in [&b"<not"[..], b"", b"<!DOCTYPE a [<!ENTITY b 'c'>]><a/>"] {
        let bytes = package(&[
            ("word/document.xml", word.as_bytes(), false),
            ("word/header1.xml", header, false),
        ]);
        let file = dir.put("head.docx", &bytes);
        assert!(read_blocks(&file).contains("Body"));
        assert!(search_text(&file).contains("Body"));
        assert_eq!(replace(&[&file], "Body", NEW, &[]).code, 1);
        assert_eq!(fs::read(&file).unwrap(), bytes);
    }
    let rels = br#"<Relationships><Relationship Id="r1" Type="x/notesSlide" Target="../notesSlides/notesSlide1.xml"/></Relationships>"#;
    let slide: (&str, &[u8], bool) = ("ppt/slides/slide1.xml", b"<s><p><t>Body</t></p></s>", false);
    let linked: (&str, &[u8], bool) = ("ppt/slides/_rels/slide1.xml.rels", rels, false);
    for parts in [
        vec![slide, linked],
        vec![
            slide,
            linked,
            ("ppt/notesSlides/notesSlide1.xml", &b"<not"[..], false),
        ],
        vec![
            slide,
            ("ppt/slides/_rels/slide1.xml.rels", &b"<not"[..], false),
        ],
    ] {
        let file = dir.put("notes.pptx", &package(&parts));
        assert!(read_blocks(&file).contains("Body"));
        assert!(search_text(&file).contains("Body"));
    }
}

#[test]
fn many_stored_spaces_do_not_grow_the_reading() {
    let dir = Dir::new();
    let body = format!(
        "<text:p>A{}B</text:p>",
        "<text:s text:c=\"100000\"/>".repeat(50)
    );
    let file = dir.put("wide.odt", &bare_odt(&body));
    let text = search_text(&file);
    assert!(text.len() <= 2 + 50 * 40, "{}", text.len());

    // A declared slide footer is read once, however many slides show it.
    let slides = r#"<draw:page presentation:use-footer-name="F"/>"#.repeat(200);
    let body = format!(
        r#"<office:presentation><presentation:footer-decl presentation:name="F">{}</presentation:footer-decl>{slides}</office:presentation>"#,
        "Fuss ".repeat(2000)
    );
    let text = search_text(&open_parts(&dir, "footer.odp", &body, "", ""));
    assert!(
        text.contains("Fuss") && text.len() < 20_000,
        "{}",
        text.len()
    );
}

#[test]
fn a_file_of_mixed_or_named_charsets_is_not_written_in_the_wrong_one() {
    let dir = Dir::new();
    // Mostly UTF-8 with one stray byte: nothing is changed and nothing is claimed.
    let mixed = ["Mühlgasse Grüße\n".as_bytes(), b"\xff\n"].concat();
    let file = dir.put("mixed.txt", &mixed);
    for flags in [&["--count-only"][..], &[]] {
        let done = replace(&[&file], "gasse", "weg", flags);
        assert!(done.code == 1 && done.out.contains("UTF-8"), "{}", done.out);
        assert_eq!(fs::read(&file).unwrap(), mixed);
    }
    // A German Windows-1252 file may hold a pair that happens to be UTF-8 as well.
    let file = dir.put("fun.txt", b"\x84Spa\xdf\x93 M\xfcller K\xf6ln\n");
    assert_eq!(
        line(&replace(&[&file], "Köln", "Bonn", &[]), &file),
        "vorher=1 ersetzt=1 danach=0"
    );
    for (name, before, after) in [
        (
            "a.xml",
            &b"<?xml version=\"1.0\" encoding=\"ISO-8859-1\"?><a>Weg</a>"[..],
            &b"<?xml version=\"1.0\" encoding=\"ISO-8859-1\"?><a>M\xfchle</a>"[..],
        ),
        (
            "a.html",
            &b"<meta charset=\"windows-1252\"><p>Weg</p>"[..],
            &b"<meta charset=\"windows-1252\"><p>M\xfchle</p>"[..],
        ),
        (
            "b.htm",
            &b"<meta http-equiv=\"Content-Type\" content=\"text/html; charset=iso-8859-1\">Weg"[..],
            &b"<meta http-equiv=\"Content-Type\" content=\"text/html; charset=iso-8859-1\">M\xfchle"[..],
        ),
        (
            "u.xml",
            &b"<?xml version=\"1.0\" encoding=\"utf-8\"?><a>Weg</a>"[..],
            "<?xml version=\"1.0\" encoding=\"utf-8\"?><a>Mühle</a>".as_bytes(),
        ),
        // The mark at the beginning counts before the name in the file.
        (
            "bom.html",
            "\u{feff}<meta charset=\"windows-1252\"><p>Weg</p>".as_bytes(),
            "\u{feff}<meta charset=\"windows-1252\"><p>Mühle</p>".as_bytes(),
        ),
    ] {
        let file = dir.put(name, before);
        assert_eq!(
            line(&replace(&[&file], "Weg", "Mühle", &[]), &file),
            "vorher=1 ersetzt=1 danach=0"
        );
        assert_eq!(fs::read(&file).unwrap(), after, "{name}");
    }
    let euro = dir.put("e.html", b"<meta charset=windows-1252>Weg");
    assert_eq!(replace(&[&euro], "Weg", "1 €", &[]).code, 0);
    assert_eq!(
        fs::read(&euro).unwrap(),
        b"<meta charset=windows-1252>1 \x80"
    );
    // Another named charset: plain letters only.
    let latin2 = b"<?xml version=\"1.0\" encoding=\"ISO-8859-2\"?><a>Weg</a>";
    let file = dir.put("l.xml", latin2);
    let done = replace(&[&file], "Weg", "Mühle", &[]);
    assert!(
        done.code == 1 && done.out.contains("Windows-1252"),
        "{}",
        done.out
    );
    assert_eq!(fs::read(&file).unwrap(), latin2);
    assert_eq!(replace(&[&file], "Weg", "Tal", &[]).code, 0);
}
