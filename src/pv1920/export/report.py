"""Human-readable build report, kept outside both publication trees."""


def markdown(report):
    lines = [
        "# Static export report",
        "",
        f"Site: {report['site']['files']:,} files; {report['site']['bytes']:,} bytes "
        f"({report['site']['bytes'] / 1_000_000:.3f} MB). Under 2 MB: {report['site']['under_2_mb']}.",
        f"Assets: {report['assets']['files']:,} files; {report['assets']['bytes']:,} bytes "
        f"({report['assets']['bytes'] / 1_000_000:.3f} MB).",
        "",
        f"Search: {report['search']['segments']:,} segments in each language; "
        f"{report['search']['gzip_bytes']:,} bytes compressed in total.",
        f"Related passages: {report['similar']['segments']:,} segment files; "
        "up to ten neighbours for French, English, and both languages.",
        "Facsimiles: " + "; ".join(f"{name}: {count:,}" for name, count in report["pages"].items()) + ".",
        "",
        f"Publication gate: {'PASS' if report['gate']['passed'] else 'FAIL'}; "
        f"{len(report['gate']['failures']):,} failures; "
        f"{report['gate']['warning_count']:,} historical-text warnings.",
        "Exact files, JSON paths, and warning terms are recorded in export-report.json.",
        "",
        "| GET route | Decision | Files | Query handling / reason |",
        "| --- | --- | ---: | --- |",
    ]
    if report.get("outputs"):
        lines[2:2] = [
            f"Site tree: `{report['outputs']['site']}`",
            f"Assets tree: `{report['outputs']['assets']}`",
            f"Assets base: `{report['outputs']['assets_base']}`",
            "",
        ]
    for route in report["routes"]:
        note = "; ".join(str(route[k]) for k in ("query", "reason") if k in route)
        lines.append(f"| `{route['route']}` | {route['decision']} | {route['files']:,} | {note} |")
    lines += [
        "",
        "Publication adaptations:",
        "",
        "- Numeric search scores are used while ranking and removed from published JSON; "
        "the browser exposes only lexical/related/both match categories.",
        "- Historical alternate labels, snippets, notes, and scope text use the gate’s allowed "
        "label/text field names. Duplicate Markdown fields are omitted; HTML and plain text remain.",
        "- One printed-topic ID uses the public alias `t.conservatory-measures`; its historical "
        "label is unchanged.",
        "- The client filters complete concept records and combines narrower concepts locally. "
        "Default API records are also materialised separately.",
        "- MiniSearch 7.1.0 loads lazily from the specified CDN. No query model is loaded.",
        "",
        f"Elapsed export time: {report['elapsed_seconds']:.2f} seconds.",
        "",
    ]
    if report.get("validation"):
        lines += ["Validation:", ""] + ["- " + item for item in report["validation"]] + [""]
    return "\n".join(lines)
