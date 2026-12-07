import styles from "./patch-lab.module.css";

export function CodeBlock({ label, children }: { label: string; children: string }) {
  return <pre className={styles.codeBlock} tabIndex={0} aria-label={label}><code>{children}</code></pre>;
}

type DiffRow = {
  kind: "added" | "removed" | "context" | "hunk";
  before?: number;
  after?: number;
  text: string;
};

export function ReviewedDiff({ diff }: { diff?: string }) {
  if (!diff) return <p className="panel-description">This receipt has no saved code diff.</p>;

  const [original, candidate, ...lines] = diff.replace(/\n$/, "").split("\n");
  const path = /^(?:\+\+\+ candidate\/|\+\+\+ b\/)(.+)$/.exec(candidate ?? "")?.[1];
  const originalPaths = candidate?.startsWith("+++ b/") ? [`--- a/${path}`]
    : [`--- baseline/${path}`, `--- original/${path}`];
  const raw = <CodeBlock label="Saved code diff">{diff}</CodeBlock>;
  if (!path || !originalPaths.includes(original)) return raw;

  const rows: DiffRow[] = [];
  let before = 0;
  let after = 0;
  let additions = 0;
  let removals = 0;
  for (const line of lines) {
    const hunk = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/.exec(line);
    if (hunk) {
      before = Number(hunk[1]);
      after = Number(hunk[2]);
      rows.push({ kind: "hunk", text: line });
    } else if (line.startsWith("-")) {
      removals++;
      rows.push({ kind: "removed", before: before++, text: line.slice(1) });
    } else if (line.startsWith("+")) {
      additions++;
      rows.push({ kind: "added", after: after++, text: line.slice(1) });
    } else if (line.startsWith(" ")) {
      rows.push({ kind: "context", before: before++, after: after++, text: line.slice(1) });
    } else {
      return raw;
    }
  }

  return <div className={styles.diff}>
    <div className={styles.diffHeader}>
      <code>{path}</code>
      <span><span className={styles.diffAdded}>{additions} added</span> · <span className={styles.diffRemoved}>{removals} removed</span></span>
    </div>
    <table className={styles.diffTable} aria-label={`Changes to ${path}`}>
      <colgroup><col className={styles.diffNumber} /><col className={styles.diffNumber} /><col /></colgroup>
      <thead><tr><th scope="col">Before</th><th scope="col">After</th><th scope="col">Code</th></tr></thead>
      <tbody>
        {rows.map((row, index) => row.kind === "hunk"
          ? <tr key={index} data-kind={row.kind}><td colSpan={3}><code>{row.text}</code></td></tr>
          : <tr key={index} data-kind={row.kind}>
            <td>{row.before}</td><td>{row.after}</td>
            <td><div className={styles.diffLine}>
              <span className={styles.diffSign} aria-hidden="true">{row.kind === "removed" ? "−" : row.kind === "added" ? "+" : ""}</span>
              {row.kind !== "context" && <span className={styles.visuallyHidden}>{row.kind} </span>}
              <code>{row.text}</code>
            </div></td>
          </tr>)}
      </tbody>
    </table>
  </div>;
}
