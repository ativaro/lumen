//! Keep the edges of adjacent displays together when their logical size changes.
use super::{Result, uuid};
use serde_json::Value;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) struct Point(i64, i64);

impl Point {
    pub(super) fn read(row: &Value) -> Option<Self> {
        Some(Self(
            row["position"]["x"].as_i64()?,
            row["position"]["y"].as_i64()?,
        ))
    }
    pub(super) fn value(self) -> Value {
        serde_json::json!({"x": self.0,"y": self.1})
    }
    pub(super) fn argument(self, key: &str) -> String {
        format!("output.{key}.position.{},{}", self.0, self.1)
    }
}

pub(super) struct Move {
    pub key: String,
    pub old: Point,
    pub trial: Point,
}

pub(super) fn size(mode: &Value, scale: f64, rotation: &Value) -> Result<[i64; 2]> {
    let extent = |field: &str| {
        let pixels = mode[field].as_u64().ok_or("layout")?;
        let n = (pixels as f64 / scale).round();
        if (1.0..=i32::MAX as f64).contains(&n) {
            Ok(n as i64)
        } else {
            Err("layout")
        }
    };
    let (w, h) = (extent("width")?, extent("height")?);
    match rotation.as_u64() {
        Some(1 | 4 | 16 | 64) => Ok([w, h]),
        Some(2 | 8 | 32 | 128) => Ok([h, w]),
        _ => Err("layout"),
    }
}

pub(super) fn plan(state: &Value, row: &Value, new: [i64; 2]) -> Result<Vec<Move>> {
    let current_size = |r: &Value| {
        size(
            &r["mode"],
            r["scale"].as_f64().ok_or("layout")?,
            &r["rotation"],
        )
    };
    let old = current_size(row)?;
    let mut screens = Vec::new();
    let outputs = state["outputs"].as_array().ok_or("invalid")?;
    if old == new || outputs.iter().filter(|r| r["enabled"] == true).count() == 1 {
        return Ok(vec![]);
    }
    for r in outputs.iter().filter(|r| r["enabled"] == true) {
        if r["replicated"] == true {
            return Err("layout");
        }
        let pos = Point::read(r).ok_or("layout")?;
        let key = r["key"].as_str().filter(|v| uuid(v)).ok_or("layout")?;
        screens.push((key, [pos.0, pos.1], current_size(r)?));
    }
    // A straight row or column has an unambiguous set of trailing monitors.
    // For offset screens the perpendicular edges must still touch after resizing.
    for axis in 0..2 {
        let cross = 1 - axis;
        screens.sort_unstable_by_key(|(_, pos, _)| pos[axis]);
        if !screens.windows(2).all(|pair| {
            let (a, ap, asize) = pair[0];
            let (b, bp, bsize) = pair[1];
            let ah = if row["key"] == a {
                new[cross]
            } else {
                asize[cross]
            };
            let bh = if row["key"] == b {
                new[cross]
            } else {
                bsize[cross]
            };
            ap[axis] + asize[axis] == bp[axis]
                && ap[cross] + ah > bp[cross]
                && bp[cross] + bh > ap[cross]
        }) {
            continue;
        }
        let i = screens
            .iter()
            .position(|(k, _, _)| row["key"] == *k)
            .ok_or("layout")?;
        let delta = new[axis] - old[axis];
        if delta == 0 {
            return Ok(vec![]);
        }
        return Ok(screens[i + 1..]
            .iter()
            .map(|(key, pos, _)| {
                let mut trial = *pos;
                trial[axis] += delta;
                Move {
                    key: (*key).to_owned(),
                    old: Point(pos[0], pos[1]),
                    trial: Point(trial[0], trial[1]),
                }
            })
            .collect());
    }
    Err("layout")
}

// The UI submits the complete intended arrangement in compositor coordinates.
// Reject partial or disconnected layouts before issuing any compositor command.
/// Reuse the remembered position of a former replica when it still fits.
pub(super) fn extend(state: &Value, row: &Value) -> Result<Option<Move>> {
    let rectangle = |r: &Value| -> Result<(Point, i64, i64)> {
        let p = Point::read(r).ok_or("changed")?;
        let [w, h] = size(
            &r["mode"],
            r["scale"].as_f64().ok_or("changed")?,
            &r["rotation"],
        )?;
        Ok((
            p,
            p.0.checked_add(w).ok_or("invalid")?,
            p.1.checked_add(h).ok_or("invalid")?,
        ))
    };
    let (old, right, bottom) = rectangle(row)?;
    let mut touches = false;
    let mut overlaps = false;
    let mut free = None;
    for other in state["outputs"]
        .as_array()
        .ok_or("invalid")?
        .iter()
        .filter(|r| r["enabled"] == true && r["replicated"] != true && r["key"] != row["key"])
    {
        let (p, x, y) = rectangle(other)?;
        let dx = right.min(x).cmp(&old.0.max(p.0));
        let dy = bottom.min(y).cmp(&old.1.max(p.1));
        overlaps |= dx.is_gt() && dy.is_gt();
        touches |= (dx.is_eq() && dy.is_gt()) || (dy.is_eq() && dx.is_gt());
        if free.is_none_or(|last: Point| x > last.0) {
            free = Some(Point(x, p.1));
        }
    }
    if touches && !overlaps {
        return Ok(None);
    }
    let trial = free.ok_or("layout")?;
    if trial
        .0
        .checked_add(right - old.0)
        .is_none_or(|x| x > i64::from(i32::MAX))
    {
        return Err("layout");
    }
    Ok(Some(Move {
        key: row["key"].as_str().ok_or("changed")?.into(),
        old,
        trial,
    }))
}

pub(super) fn arrangement(state: &Value, proposed: &str) -> Result<Vec<Move>> {
    use std::collections::BTreeMap;
    let destinations: BTreeMap<String, [i32; 2]> =
        serde_json::from_str(proposed).map_err(|_| "invalid")?;
    let outputs = state["outputs"].as_array().ok_or("invalid")?;
    let mut rectangles = Vec::new();
    let mut moves = Vec::new();
    for row in outputs.iter().filter(|r| r["enabled"] == true) {
        if row["replicated"] == true {
            return Err("mirrored");
        }
        let key = row["key"].as_str().filter(|k| uuid(k)).ok_or("changed")?;
        let &[x, y] = destinations.get(key).ok_or("changed")?;
        let trial = Point(i64::from(x), i64::from(y));
        let old = Point::read(row).ok_or("changed")?;
        let [w, h] = size(
            &row["mode"],
            row["scale"].as_f64().ok_or("changed")?,
            &row["rotation"],
        )?;
        if x < 0 || y < 0 || trial.0 + w > i64::from(i32::MAX) || trial.1 + h > i64::from(i32::MAX)
        {
            return Err("invalid");
        }
        rectangles.push((trial.0, trial.1, trial.0 + w, trial.1 + h));
        if old != trial {
            moves.push(Move {
                key: key.to_owned(),
                old,
                trial,
            });
        }
    }
    let count = rectangles.len();
    if count < 2 || count != destinations.len() {
        return Err("changed");
    }
    if !rectangles.iter().any(|r| r.0 == 0) || !rectangles.iter().any(|r| r.1 == 0) {
        return Err("invalid");
    }
    let mut edges = vec![Vec::new(); count];
    for (i, a) in rectangles.iter().enumerate() {
        for (j, b) in rectangles[..i].iter().enumerate() {
            let dx = a.2.min(b.2) - a.0.max(b.0);
            let dy = a.3.min(b.3) - a.1.max(b.1);
            if dx > 0 && dy > 0 {
                return Err("overlap");
            }
            if (dx == 0 && dy > 0) || (dy == 0 && dx > 0) {
                edges[i].push(j);
                edges[j].push(i);
            }
        }
    }
    let mut visited = vec![false; count];
    let mut todo = vec![0];
    while let Some(i) = todo.pop() {
        if !visited[i] {
            visited[i] = true;
            todo.extend_from_slice(&edges[i]);
        }
    }
    if visited.contains(&false) {
        return Err("disconnected");
    }
    if moves.is_empty() {
        return Err("unchanged");
    }
    Ok(moves)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    fn row(id: u8, x: i64, y: i64) -> Value {
        json!({"enabled":true,"key":format!("00000000-0000-0000-0000-{id:012}"),
        "mode":{"width":1200,"height":800},"rotation":1,"scale":1.0,"position":{"x":x,"y":y}})
    }
    #[test]
    fn preserves_edges_in_columns_and_handles_rotation() {
        let a = row(1, 0, 0);
        let b = row(2, 0, 800);
        let mut c = row(3, 0, 1600);
        c["rotation"] = json!(2);
        let state = json!({"outputs":[a,b,c]});
        let moves = plan(&state, &b, [960, 640]).unwrap();
        assert_eq!(moves.len(), 1);
        assert_eq!(moves[0].trial, Point(0, 1440));
        assert_eq!(size(&c["mode"], 1.0, &c["rotation"]), Ok([800, 1200]));
    }
    #[test]
    fn ambiguous_arrangement_can_change_refresh_but_not_geometry() {
        let a = row(1, 0, 0);
        let state = json!({"outputs":[a,row(2,300,100)]});
        assert!(matches!(plan(&state, &a, [600, 400]), Err("layout")));
        assert!(plan(&state, &a, [1200, 800]).unwrap().is_empty());
    }
    #[test]
    fn validates_the_entire_layout_in_scaled_and_rotated_coordinates() {
        let a = row(1, 0, 0);
        let mut b = row(2, 1200, 0);
        b["scale"] = json!(2.0);
        b["rotation"] = json!(2);
        let c = row(3, 1600, 0);
        let state = json!({"outputs":[a,b,c]});
        let positions = |x: i32, y: i32| {
            json!({a["key"].as_str().unwrap():[0,0],b["key"].as_str().unwrap():[1200,0],c["key"].as_str().unwrap():[x,y]}).to_string()
        };
        assert_eq!(arrangement(&state, &positions(1200, 600)).unwrap().len(), 1);
        assert!(matches!(
            arrangement(&state, &positions(1200, 599)),
            Err("overlap")
        ));
        assert!(matches!(
            arrangement(&state, &positions(1600, 600)),
            Err("disconnected")
        ));
        assert!(matches!(
            arrangement(&state, &positions(1600, 0)),
            Err("unchanged")
        ));
        assert!(matches!(arrangement(&state, "{}"), Err("changed")));
        let mut mirror = state.clone();
        mirror["outputs"][1]["replicated"] = json!(true);
        assert!(matches!(
            arrangement(&mirror, &positions(1200, 600)),
            Err("mirrored")
        ));
    }
}
