//! The word search over the invented retrieval set (`tests/retrieval/`), against floors measured on it.
//! The server measures the same set with the model (`rust/src/worker/encoder.rs`).
#[path = "retrieval/measure.rs"]
mod measure;
use measure::{SETS, Set, measure, report};

/// Recall@5, MRR@5 and exact Recall@5 per half: measured on 25.11.2026 minus 0.02, rounded down
/// (eingestellt 0.579, 0.502, 0.975; zurückgehalten 0.593, 0.531, 1.000).
const FLOORS: [(f64, f64, f64); 2] = [(0.55, 0.48, 0.95), (0.57, 0.51, 0.98)];

#[test]
fn word_search_meets_its_floors() {
    for ((name, json), (recall, mrr, exact)) in SETS.into_iter().zip(FLOORS) {
        let set = Set::load(json);
        let sums = measure(&set, |_, ranking| ranking.ordered(None, &[], true));
        eprintln!("{}", report(&format!("Wortsuche, {name}"), &sums));
        assert!(sums["all"].recall() >= recall, "{name}");
        assert!(sums["all"].mrr() >= mrr, "{name}");
        assert!(sums["exact"].recall() >= exact, "{name}");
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
