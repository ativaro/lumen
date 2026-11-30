//! Stateless, offline calculation for the desktop search. One process per query.
use fend_core::{Context, DecimalSeparatorStyle, Interrupt, SpanKind};
use rustix::process::{Resource, Rlimit, getrlimit, setrlimit};
use serde_json::json;
use std::{
    io::{self, Read},
    time::{Duration, Instant},
};

struct Deadline(Instant);

impl Interrupt for Deadline {
    fn should_interrupt(&self) -> bool {
        Instant::now() >= self.0
    }
}

// fend accepts misplaced thousands separators. Check each literal before handing
// it over so a decimal comma from another locale can never turn 2,5 into 25.
fn number(literal: &str, decimal: char, group: char, output_decimal: char) -> Option<String> {
    let (integer, fraction) = match literal.split_once(decimal) {
        Some((whole, tail)) if !tail.is_empty() && tail.bytes().all(|c| c.is_ascii_digit()) => {
            (whole, Some(tail))
        }
        Some(_) => return None,
        None => (literal, None),
    };
    if integer.contains(group) {
        let mut groups = integer.split(group);
        let first = groups.next()?;
        if first.is_empty() || first.len() > 3 || first == "0" || !groups.all(|g| g.len() == 3) {
            return None;
        }
    }
    let mut output = integer.replace(group, "");
    if output.is_empty() {
        output.push('0');
    }
    if let Some(fraction) = fraction {
        output.push(output_decimal);
        output.push_str(fraction);
    }
    Some(output)
}

fn normalize_numbers(input: &str, comma: bool) -> Option<String> {
    let (decimal, group) = if comma { (',', '.') } else { ('.', ',') };
    let mut expression = String::with_capacity(input.len());
    let mut start = 0;
    for (end, c) in input
        .char_indices()
        .chain(std::iter::once((input.len(), ' ')))
    {
        if c.is_ascii_digit() || matches!(c, ',' | '.') {
            continue;
        }
        if start < end {
            let literal = &input[start..end];
            let value = number(literal, decimal, group, decimal)
                .or_else(|| number(literal, group, decimal, decimal))?;
            expression.push_str(&value);
        }
        if end < input.len() {
            expression.push(c);
        }
        start = end + c.len_utf8();
    }
    Some(expression)
}

fn localize_terms(input: &str) -> String {
    let words = regex::Regex::new(r"[A-Za-zÄÖÜäöüß]+").expect("constant word pattern");
    words
        .replace_all(input, |caps: &regex::Captures<'_>| {
            let word = &caps[0];
            match word.to_lowercase().as_str() {
                "von" => "of",
                "prozent" => "%",
                "sekunde" | "sekunden" => "s",
                "minute" | "minuten" => "min",
                "stunde" | "stunden" => "h",
                "tag" | "tage" | "tagen" => "days",
                "woche" | "wochen" => "weeks",
                "millimeter" | "millimetern" => "mm",
                "zentimeter" | "zentimetern" => "cm",
                "meter" | "metern" => "m",
                "kilometer" | "kilometern" => "km",
                "zoll" => "inches",
                "fuß" | "fuss" => "feet",
                "gramm" => "g",
                "kilogramm" => "kg",
                "milliliter" | "millilitern" => "mL",
                "liter" | "litern" => "L",
                _ => word,
            }
            .to_owned()
        })
        .into_owned()
}

fn calculate(expression: &str, comma: bool) -> Option<String> {
    if expression.is_empty()
        || expression.len() > 512
        || !expression
            .chars()
            .all(|c| c.is_alphanumeric() || " .,()%+-*/^°×÷−µ".contains(c))
    {
        return None;
    }
    let expression = normalize_numbers(expression, comma)?
        .replace('×', "*")
        .replace('÷', "/")
        .replace('−', "-");
    let expression = localize_terms(&expression);
    let mut context = Context::new();
    if comma {
        context.set_decimal_separator_style(DecimalSeparatorStyle::Comma);
    }
    let deadline = Deadline(Instant::now() + Duration::from_millis(180));
    let value = fend_core::evaluate_with_interrupt(&expression, &mut context, &deadline).ok()?;
    let result = value.get_main_result();
    if result.len() > 128
        || result.chars().any(char::is_control)
        || !value
            .get_main_result_spans()
            .any(|span| span.kind() == SpanKind::Number)
    {
        return None;
    }
    Some(
        result
            .strip_prefix("approx. ")
            .map_or_else(|| result.to_owned(), |n| format!("≈ {n}")),
    )
}

fn main() {
    // Bound allocations as well as time, including intermediate big integers.
    let current = getrlimit(Resource::As);
    let limit = current.current.unwrap_or(u64::MAX).min(96 * 1024 * 1024);
    let mut input = Vec::new();
    let value = if setrlimit(
        Resource::As,
        Rlimit {
            current: Some(limit),
            maximum: current.maximum,
        },
    )
    .is_ok()
        && io::stdin().take(4097).read_to_end(&mut input).is_ok()
        && input.len() <= 4096
    {
        serde_json::from_slice::<String>(&input)
            .ok()
            .and_then(|s| calculate(&s, std::env::args().nth(1).as_deref() == Some("--comma")))
    } else {
        None
    };
    let reply = json!({ "result": value });
    println!("{reply}");
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn arithmetic_and_units() {
        for (expression, comma, expected) in [
            ("(2 + 3) × 4", false, "20"),
            ("0.1+0.2", false, "0.3"),
            ("2,5 km in m", true, "2500 m"),
            ("2,5 km in m", false, "2500 m"),
            ("2.5 km in m", true, "2500 m"),
            ("1,234.5 + 1", true, "1235,5"),
            ("1.234,5 + 1", false, "1235.5"),
            ("1,234 + 1", false, "1235"),
            ("1,234 + 1", true, "2,234"),
            ("1 inch to cm", false, "2.54 cm"),
            ("15 % von 80", true, "12"),
            ("32 °F to °C", false, "0 °C"),
            ("1 GiB to MiB", false, "1024 MiB"),
            ("90 Minuten in Stunden", true, "1,5 h"),
            ("1 Zoll in Zentimeter", true, "2,54 cm"),
            ("12 Prozent von 50", true, "6"),
            ("42", false, "42"),
        ] {
            assert_eq!(
                calculate(expression, comma).as_deref(),
                Some(expected),
                "{expression}"
            );
        }
    }
    #[test]
    fn unsupported_input_has_no_copyable_result() {
        for input in [
            "",
            "1 / 0",
            "1,23,45 + 1",
            "1..1+2",
            "2 m to kg",
            "2 +",
            "x=2; x+1",
            "2\n3",
            &"9".repeat(513),
        ] {
            assert!(calculate(input, false).is_none(), "{input}");
        }
    }
}
