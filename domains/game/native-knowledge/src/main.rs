use serde_json::{Value, json};
use std::{env, error::Error, fs};

fn first_arg<'a>(args: &'a [String], flag: &str) -> Option<&'a str> {
    args.iter()
        .position(|arg| arg == flag)
        .and_then(|i| args.get(i + 1))
        .map(String::as_str)
}

fn filter(raw: Option<&str>) -> Option<String> {
    raw.map(|s| s.trim().to_lowercase())
        .filter(|s| !s.is_empty())
}

fn limit(raw: Option<&str>) -> usize {
    let Some(raw) = raw else { return 50 };
    let raw = raw.trim();
    let parsed = if let Some(s) = raw.strip_prefix("0x").or_else(|| raw.strip_prefix("0X")) {
        u64::from_str_radix(s, 16).ok().map(|n| n as f64)
    } else if let Some(s) = raw.strip_prefix("0b").or_else(|| raw.strip_prefix("0B")) {
        u64::from_str_radix(s, 2).ok().map(|n| n as f64)
    } else if let Some(s) = raw.strip_prefix("0o").or_else(|| raw.strip_prefix("0O")) {
        u64::from_str_radix(s, 8).ok().map(|n| n as f64)
    } else {
        raw.parse::<f64>().ok()
    };
    parsed
        .filter(|n| n.is_finite() && *n > 0.0 && n.fract() == 0.0)
        .map_or(50, |n| n.min(200.0) as usize)
}

fn matches_field(item: &Value, key: &str, fallback: Option<&str>, expected: Option<&str>) -> bool {
    expected.is_none_or(|expected| {
        item.get(key)
            .filter(|v| !v.is_null())
            .or_else(|| fallback.and_then(|k| item.get(k)))
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_lowercase()
            == expected
    })
}

fn run(args: &[String]) -> Result<Value, Box<dyn Error>> {
    let kind = first_arg(args, "--type").unwrap_or("sources");
    let (file, key) = match kind {
        "sources" => ("game_external_knowledge_base_r1.json", "sources"),
        "teardowns" => ("game_teardown_queue_r1.json", "targets"),
        "skills" => ("game_external_skill_watchlist_r1.json", "skills"),
        _ => return Err(format!("Unknown knowledge query type: {kind}").into()),
    };
    let game_root = env::current_dir()?;
    let source: Value = serde_json::from_slice(&fs::read(game_root.join("knowledge").join(file))?)?;
    let items = source[key]
        .as_array()
        .ok_or("knowledge source must contain an array")?;
    let mut query = json!({"type": kind});
    for field in ["q", "category", "authority", "status"] {
        if let Some(raw) = first_arg(args, &format!("--{field}")) {
            query[field] = json!(raw);
        }
    }
    let q = filter(first_arg(args, "--q"));
    let category = filter(first_arg(args, "--category"));
    let authority = filter(first_arg(args, "--authority"));
    let status = filter(first_arg(args, "--status"));
    let limit = limit(first_arg(args, "--limit"));
    query["limit"] = json!(limit);
    let matched: Vec<&Value> = items
        .iter()
        .filter(|item| {
            q.as_ref()
                .is_none_or(|q| item.to_string().to_lowercase().contains(q))
                && matches_field(item, "category", None, category.as_deref())
                && matches_field(
                    item,
                    "authorityClass",
                    Some("instructionAuthority"),
                    authority.as_deref(),
                )
                && matches_field(item, "status", None, status.as_deref())
        })
        .collect();
    Ok(json!({
        "schemaVersion": 1,
        "kind": "ordivon.game.external-knowledge-query",
        "query": query,
        "totalMatched": matched.len(),
        "returned": matched.len().min(limit),
        "items": matched.into_iter().take(limit).collect::<Vec<_>>(),
        "semanticAuthorityClaimed": false,
        "notes": [
            "This surface retrieves source-grounded knowledge; it does not rank, recommend, approve, reject, or select game ideas.",
            "Source authority remains bounded to each record's declared native scope and evidence limit."
        ]
    }))
}

fn main() -> Result<(), Box<dyn Error>> {
    let args: Vec<String> = env::args().skip(1).collect();
    println!("{}", serde_json::to_string_pretty(&run(&args)?)?);
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn limits_and_first_occurrence() {
        for (raw, expected) in [
            (None, 50),
            (Some("0"), 50),
            (Some("-1"), 50),
            (Some("1.5"), 50),
            (Some("NaN"), 50),
            (Some("Infinity"), 50),
            (Some("0x10"), 16),
            (Some("201"), 200),
        ] {
            assert_eq!(limit(raw), expected);
        }
        let args = ["--q", "first", "--q", "second"].map(String::from);
        assert_eq!(first_arg(&args, "--q"), Some("first"));
    }
}
