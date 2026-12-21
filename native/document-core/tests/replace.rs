//! `lumen-document replace` end to end: the program is started, the files are built here and read back.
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
    let bad_xml = dir.put(
        "bad.docx",
        &package(&[("word/document.xml", b"<w:document><w:p>Lindenweg 12", false)]),
    );
    let missing = dir.0.join("gone.docx");
    let others: Vec<Vec<u8>> = [&junk, &cut, &sheet, &text, &bad_xml]
        .iter()
        .map(|p| fs::read(p).unwrap())
        .collect();

    let done = replace(
        &[&junk, &cut, &sheet, &text, &bad_xml, &missing, &good],
        OLD,
        NEW,
        &[],
    );
    assert_eq!(done.code, 1, "{}", done.out);
    for path in [&junk, &cut, &sheet, &text, &bad_xml, &missing] {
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
    let last = done.out.lines().last().unwrap();
    assert!(
        last.starts_with("Summe: Dateien=7") && last.contains("Fehler=6"),
        "{last}"
    );
    let now: Vec<Vec<u8>> = [&junk, &cut, &sheet, &text, &bad_xml]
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
