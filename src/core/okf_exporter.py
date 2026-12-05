#!/usr/bin/env python3
"""Graphify & Google OKF (Open Knowledge Format) v0.1 Integration Proof-of-Concept.

This script implements both:
1. An Exporter: Turns Graphify's graph.json (NetworkX node-link data) into a
   strictly compliant OKF v0.1 bundle.
2. An Extractor: Reads an OKF v0.1 bundle and reconstructs a Graphify-compatible
   knowledge graph with nodes and directed links.
"""

from __future__ import annotations
import json
import os
import re
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
import yaml

from src.core.okf_validator import split_frontmatter

_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)

# Helper to sanitize label to safe filename
def safe_filename(label: str) -> str:
    cleaned = re.sub(r'[\\/*?:"<>|#^[\]]', "", label.replace("\r\n", " ").replace("\r", " ").replace("\n", " ")).strip()
    cleaned = re.sub(r"\.(md|mdx|qmd|markdown)$", "", cleaned, flags=re.IGNORECASE)
    cleaned = cleaned.rstrip(". ")
    # Ensure it starts with alphanumeric or fallback
    if not re.search(r"\w", cleaned, flags=re.UNICODE):
        return "unnamed_concept"
    # Replace spaces with underscores
    cleaned = cleaned.replace(" ", "_")
    cleaned = cleaned.rstrip(". ")
    if cleaned.upper() in _RESERVED_NAMES or cleaned.split(".")[0].upper() in _RESERVED_NAMES:
        cleaned = f"_{cleaned}"
    # Limit to 100 bytes
    b = cleaned.encode("utf-8")
    if len(b) > 100:
        cleaned = b[:90].decode("utf-8", "ignore").rstrip(". ") + "_trunc"
    return cleaned


def export_to_okf_bundle(graph_json_path: str | Path, output_dir: str | Path) -> None:
    """Read a Graphify graph.json and export it as an OKF v0.1 bundle directory."""
    print(f"📥 Loading Graphify graph from: {graph_json_path}")
    with open(graph_json_path, "r", encoding="utf-8") as f:
        graph_data = json.load(f)

    root = Path(output_dir)
    root.mkdir(parents=True, exist_ok=True)
    concepts_root = root / "concepts"
    concepts_root.mkdir(parents=True, exist_ok=True)

    nodes = graph_data.get("nodes", [])
    links = graph_data.get("links", [])
    
    print(f"📊 Read {len(nodes)} nodes and {len(links)} links from graph.json.")

    # 1. Map nodes to helper dicts and compute community-to-nodes map
    node_by_id = {n["id"]: n for n in nodes}
    community_map: dict[str, list[dict]] = {}
    
    # Pre-generate unique filenames for each node to ensure consistent linking
    node_filenames: dict[str, str] = {}
    used_filenames: set[str] = set()
    
    for n in nodes:
        base = safe_filename(n.get("label", n["id"]))
        candidate = base
        idx = 1
        while candidate.lower() in used_filenames:
            candidate = f"{base}_{idx}"
            idx += 1
        used_filenames.add(candidate.lower())
        node_filenames[n["id"]] = candidate

    # Distinct community names can sanitize to the same directory ("A/B" vs "AB").
    community_dirs: dict[str, str] = {}
    used_dirs: set[str] = set()

    def _community_dir(cname: str) -> str:
        if cname not in community_dirs:
            base = safe_filename(cname)
            candidate = base
            idx = 1
            while candidate.lower() in used_dirs:
                candidate = f"{base}_{idx}"
                idx += 1
            used_dirs.add(candidate.lower())
            community_dirs[cname] = candidate
        return community_dirs[cname]

    # Group by community
    for n in nodes:
        cid = n.get("community", 0)
        cname = str(n.get("community_name") or f"Community_{cid}")
        c_dir_name = _community_dir(cname)
        n["_safe_filename"] = node_filenames[n["id"]]
        n["_community_dir"] = c_dir_name
        
        community_map.setdefault(cname, []).append(n)

    # Compile incoming/outgoing links per node
    outgoing_edges: dict[str, list[dict]] = {}
    incoming_edges: dict[str, list[dict]] = {}
    for link in links:
        src = link["source"]
        tgt = link["target"]
        rel = link.get("relation", "links")
        conf = link.get("confidence", "EXTRACTED")
        
        outgoing_edges.setdefault(src, []).append({"target": tgt, "relation": rel, "confidence": conf})
        incoming_edges.setdefault(tgt, []).append({"source": src, "relation": rel, "confidence": conf})

    # 2. Write Concept Files
    print("✍️ Generating concept files...")
    timestamp_str = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    
    for cname, cnodes in community_map.items():
        c_dir_name = community_dirs[cname]
        c_dir_path = concepts_root / c_dir_name
        c_dir_path.mkdir(parents=True, exist_ok=True)

        for n in cnodes:
            nid = n["id"]
            label = n.get("label", nid)
            ftype = n.get("file_type", "concept")
            src_file = n.get("source_file", "unknown")
            src_loc = n.get("source_location", "L1")

            # Map file type to compliant OKF type string
            okf_type = "Concept Node"
            if ftype == "code":
                okf_type = "Code Construct"
            elif ftype == "document":
                okf_type = "Technical Document"
            elif ftype == "paper":
                okf_type = "Academic Paper"

            # Prepare Frontmatter
            frontmatter = {
                "type": okf_type,
                "title": label,
                "description": f"Extracted code concept representing '{label}' at {src_loc} of {src_file}",
                "resource": src_file,
                "tags": [ftype, cname],
                "timestamp": timestamp_str,
                "graphify_id": nid
            }

            # Prepare Markdown Content
            md_lines = [
                "---",
                yaml.safe_dump(frontmatter, default_flow_style=False, allow_unicode=True).strip(),
                "---",
                "",
                f"# {label}",
                "",
                f"This concept representing `{label}` was analyzed and extracted by Graphify.",
                "",
                "## 📍 Location",
                f"- **Source File:** `{src_file}`",
                f"- **Source Location:** `{src_loc}`",
                "",
                "## 🔗 Connections",
                ""
            ]

            # Outgoing links
            md_lines.append("### Outgoing Relations")
            out_list = outgoing_edges.get(nid, [])
            if not out_list:
                md_lines.append("- *No outgoing relations.*")
            else:
                for edge in out_list:
                    tgt_node = node_by_id.get(edge["target"])
                    if tgt_node:
                        tgt_fname = tgt_node["_safe_filename"]
                        tgt_cdir = tgt_node["_community_dir"]
                        tgt_label = tgt_node.get("label", edge["target"])
                        md_lines.append(
                            f"- --({edge['relation']})--> [{tgt_label}](/concepts/{tgt_cdir}/{tgt_fname}.md) "
                            f"(Confidence: *{edge['confidence']}*)"
                        )
            md_lines.append("")

            # Incoming links
            md_lines.append("### Incoming Relations")
            in_list = incoming_edges.get(nid, [])
            if not in_list:
                md_lines.append("- *No incoming relations.*")
            else:
                for edge in in_list:
                    src_node = node_by_id.get(edge["source"])
                    if src_node:
                        src_fname = src_node["_safe_filename"]
                        src_cdir = src_node["_community_dir"]
                        src_label = src_node.get("label", edge["source"])
                        md_lines.append(
                            f"- <--({edge['relation']})-- [{src_label}](/concepts/{src_cdir}/{src_fname}.md) "
                            f"(Confidence: *{edge['confidence']}*)"
                        )
            md_lines.append("")

            # Write file
            dest_file = c_dir_path / f"{n['_safe_filename']}.md"
            dest_file.write_text("\n".join(md_lines), encoding="utf-8")

    # 3. Write index.md (No Frontmatter)
    print("📝 Writing index.md...")
    index_lines = [
        "# Graphify Knowledge Catalog Index",
        "",
        "Welcome to the catalog generated from Graphify's Knowledge Graph. Under the hood, this directory adheres strictly to Google's Open Knowledge Format (OKF v0.1).",
        "",
        "## 📁 Concept Communities",
        ""
    ]
    for cname, cnodes in community_map.items():
        c_dir_name = community_dirs[cname]
        index_lines.append(f"### {cname}")
        for n in cnodes:
            index_lines.append(f"- [{n.get('label', n['id'])}](/concepts/{c_dir_name}/{n['_safe_filename']}.md)")
        index_lines.append("")

    (root / "index.md").write_text("\n".join(index_lines), encoding="utf-8")

    # 4. Write log.md
    print("📝 Writing log.md...")
    log_lines = [
        "# Change History Log",
        "",
        f"## {datetime.now(timezone.utc).strftime('%Y-%m-%d')}",
        "- Initialized and exported OKF Bundle from Graphify Knowledge Graph.",
        f"- Exported {len(nodes)} concepts divided across {len(community_map)} communities."
    ]
    (root / "log.md").write_text("\n".join(log_lines), encoding="utf-8")

    print(f"🎉 Success: OKF Bundle exported to: {root}")


def extract_okf_bundle_to_graph(bundle_dir: str | Path, output_graph_json: str | Path) -> None:
    """Ingest an OKF v0.1 bundle directory and build a Graphify-compliant graph.json."""
    root = Path(bundle_dir)
    print(f"📥 Loading OKF Bundle from: {bundle_dir}")

    nodes: list[dict] = []
    links: list[dict] = []

    concept_files = list(root.glob("concepts/**/*.md"))
    print(f"🔍 Found {len(concept_files)} concept markdown files in OKF bundle.")

    # Track safe filename to node ID mapping for edge resolution
    # Let's map e.g., "concepts/community_5/Value.md" -> its node ID
    path_to_node_id: dict[str, str] = {}
    # Bare names/stems can repeat across communities; such keys resolve to nothing.
    ambiguous_keys: set[str] = set()

    def _register_short(key: str, nid: str) -> None:
        if key in ambiguous_keys:
            return
        if key in path_to_node_id and path_to_node_id[key] != nid:
            del path_to_node_id[key]
            ambiguous_keys.add(key)
            return
        path_to_node_id[key] = nid

    # Step 1: Read all nodes and register them
    for file in concept_files:
        try:
            content = file.read_text(encoding="utf-8-sig")
            split = split_frontmatter(content)
            if split is None:
                continue

            frontmatter = yaml.safe_load(split[0]) or {}
            if not isinstance(frontmatter, dict):
                continue

            label = frontmatter.get("title", file.stem)
            nid = frontmatter.get("graphify_id") or file.stem.lower()  # unique identifier
            
            # Map absolute-like relative path from bundle concepts root
            rel_bundle_posix = file.relative_to(root / "concepts").as_posix()
            path_to_node_id[f"/concepts/{rel_bundle_posix}"] = nid
            path_to_node_id[f"/concepts/{rel_bundle_posix}".replace(".md", "")] = nid
            path_to_node_id[f"concepts/{rel_bundle_posix}"] = nid
            path_to_node_id[f"concepts/{rel_bundle_posix}".replace(".md", "")] = nid
            _register_short(file.name, nid)
            _register_short(file.stem, nid)

            tags = frontmatter.get("tags")
            if isinstance(tags, list) and tags and isinstance(tags[-1], (str, int, float)):
                community_name = str(tags[-1])
            elif isinstance(tags, str) and tags.strip():
                community_name = tags.strip()
            else:
                community_name = "default"

            node_data = {
                "id": nid,
                "label": label,
                "file_type": "code" if frontmatter.get("type") == "Code Construct" else "document",
                "source_file": frontmatter.get("resource", "unknown"),
                "source_location": "L1",
                "community": 0,
                "community_name": community_name,
            }
            nodes.append(node_data)
        except Exception as exc:
            print(f"Error parsing concept {file}: {exc}")

    # Step 2: Parse body links to extract directed edges
    rel_line_re = re.compile(r"(?:[-*]\s*)?--\(([^)]+)\)-->\s*\[([^\]]+)\]\((/?[^\)]+)\)")
    link_re = re.compile(r"\[([^\]]+)\]\((/?[^\)]+)\)")

    for file in concept_files:
        try:
            content = file.read_text(encoding="utf-8-sig")
            split = split_frontmatter(content)
            if split is None:
                continue
            body = split[1]

            src_path = f"/concepts/{file.relative_to(root / 'concepts').as_posix()}"
            src_id = path_to_node_id.get(src_path) or path_to_node_id.get(file.name) or path_to_node_id.get(file.stem)
            if not src_id:
                continue

            # Restrict scanning strictly to the "### Outgoing Relations" section
            if "### Outgoing Relations" not in body:
                continue
            out_part = body.split("### Outgoing Relations", 1)[1]
            if "### Incoming Relations" in out_part:
                outgoing_section = out_part.split("### Incoming Relations", 1)[0]
            elif "### " in out_part:
                outgoing_section = out_part.split("### ", 1)[0]
            elif "## " in out_part:
                outgoing_section = out_part.split("## ", 1)[0]
            else:
                outgoing_section = out_part

            for line in outgoing_section.splitlines():
                line = line.strip()
                if not line or line.startswith("- *No outgoing"):
                    continue
                match = rel_line_re.search(line)
                if match:
                    rel_name, text, dest_path = match.groups()
                    clean_dest = urllib.parse.unquote(dest_path.split("?")[0].split("#")[0].strip())
                    dest_id = (
                        path_to_node_id.get(clean_dest)
                        or path_to_node_id.get(clean_dest.replace(".md", ""))
                        or path_to_node_id.get(Path(clean_dest).name)
                        or path_to_node_id.get(Path(clean_dest).stem)
                    )
                    if dest_id and src_id != dest_id:
                        link_data = {
                            "source": src_id,
                            "target": dest_id,
                            "relation": rel_name.strip(),
                            "confidence": "EXTRACTED",
                            "weight": 1.0,
                        }
                        if link_data not in links:
                            links.append(link_data)
                else:
                    for text, dest_path in link_re.findall(line):
                        clean_dest = urllib.parse.unquote(dest_path.split("?")[0].split("#")[0].strip())
                        dest_id = (
                            path_to_node_id.get(clean_dest)
                            or path_to_node_id.get(clean_dest.replace(".md", ""))
                            or path_to_node_id.get(Path(clean_dest).name)
                            or path_to_node_id.get(Path(clean_dest).stem)
                        )
                        if dest_id and src_id != dest_id:
                            link_data = {
                                "source": src_id,
                                "target": dest_id,
                                "relation": "references",
                                "confidence": "EXTRACTED",
                                "weight": 1.0,
                            }
                            if link_data not in links:
                                links.append(link_data)
        except Exception as exc:
            print(f"Error extracting links from {file}: {exc}")

    # Step 3: Write graph.json
    output_path = Path(output_graph_json)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    
    graph_out = {
        "directed": True,
        "multigraph": False,
        "graph": {},
        "nodes": nodes,
        "links": links
    }

    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(graph_out, f, indent=2)

    print(f"🎉 Success: Ingested OKF Bundle into Graphify graph.json: {output_path}")


if __name__ == "__main__":
    # Smoke tests/demo when executed directly
    import sys
    if len(sys.argv) < 3:
        print("Usage:")
        print("  graphify_okf_integration_poc.py export <graph_json_path> <output_bundle_dir>")
        print("  graphify_okf_integration_poc.py extract <bundle_dir> <output_graph_json>")
        sys.exit(1)
        
    cmd = sys.argv[1]
    if cmd == "export":
        export_to_okf_bundle(sys.argv[2], sys.argv[3])
    elif cmd == "extract":
        extract_okf_bundle_to_graph(sys.argv[2], sys.argv[3])
    else:
        print(f"Unknown command: {cmd}")
        sys.exit(1)
