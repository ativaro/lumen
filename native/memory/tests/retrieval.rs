//! The word search over the invented retrieval set (`tests/retrieval/`), against floors measured on it.
//! The server measures the same set with the model (`rust/src/worker/encoder.rs`).
#[path = "retrieval/measure.rs"]
mod measure;
use measure::{SETS, Set, measure, report};

/// Recall@5, MRR@5, exact and compound Recall@5 per half: measured on 30.11.2026 with related words
/// minus 0.02, rounded down (eingestellt 0.654, 0.558, 1.000, 1.000; zurückgehalten 0.667, 0.564,
/// 1.000, 0.750). Without related words compound was 0.125 and 0.375.
const FLOORS: [(f64, f64, f64, f64); 2] = [(0.63, 0.53, 0.98, 0.98), (0.64, 0.54, 0.98, 0.73)];

#[test]
fn word_search_meets_its_floors() {
    for ((name, json), (recall, mrr, exact, compound)) in SETS.into_iter().zip(FLOORS) {
        let set = Set::load(json);
        let sums = measure(&set, |_, ranking| ranking.ordered(None, &[], true));
        eprintln!("{}", report(&format!("Wortsuche, {name}"), &sums));
        assert!(sums["all"].recall() >= recall, "{name}");
        assert!(sums["all"].mrr() >= mrr, "{name}");
        assert!(sums["exact"].recall() >= exact, "{name}");
        assert!(sums["compound"].recall() >= compound, "{name}");
    }
}

#[test]
fn compound_question_returns_both_project_specific_versions() {
    let mut ranking = lumen_memory::Ranking::new("Welche PostgreSQL-Version?");
    ranking.push(1, "Atlas", "Dort verwenden wir PostgreSQL 17.", 2.0, false);
    ranking.push(
        2,
        "Borealis",
        "Für dieses Projekt gilt PostgreSQL 15.",
        1.0,
        false,
    );
    ranking.push(3, "Training", "Das Training ist am Montag.", 3.0, false);
    assert_eq!(ranking.ordered(None, &[], true), [0, 1]);
}
