import type { DbGrid } from "../../api/studio";

type Cell = string | null;
type Row = Cell[];
type Change =
  | { kind: "추가"; current: Row }
  | { kind: "삭제"; previous: Row }
  | { kind: "변경"; previous: Row; current: Row };

function indexRows(rows: Row[], keys: number[], label: string) {
  const index = new Map<string, Row>();
  for (const row of rows) {
    const values = keys.map((i) => row[i]);
    if (values.includes(null)) return label + " 결과의 비교 키에 NULL이 있습니다. 다른 키를 선택하세요.";
    const key = JSON.stringify(values);
    if (index.has(key)) return label + " 결과에 중복 키가 있습니다. 행을 구분할 키를 추가하세요.";
    index.set(key, row);
  }
  return index;
}

export function compareResults(base: DbGrid, current: DbGrid, keys: number[]): Change[] | string {
  const columns = current.columns;
  if ([base.columns, columns].some((names) => new Set(names).size !== names.length)) {
    return "중복된 열 이름이 있습니다. SQL에서 별칭을 지정하세요.";
  }
  const order = columns.map((name) => base.columns.indexOf(name));
  if (order.includes(-1) || order.length !== base.columns.length) {
    return "두 결과의 열 이름과 개수가 같아야 합니다.";
  }
  if (!keys.length) return "비교 키를 하나 이상 선택하세요.";
  const before = indexRows(base.rows.map((row) => order.map((i) => row[i]!)), keys, "기준");
  if (typeof before === "string") return before;
  const after = indexRows(current.rows, keys, "현재");
  if (typeof after === "string") return after;
  const changes: Change[] = [];
  for (const [key, row] of after) {
    const previous = before.get(key);
    if (!previous) changes.push({ kind: "추가", current: row });
    else if (row.some((cell, i) => cell !== previous[i])) changes.push({ kind: "변경", previous, current: row });
  }
  for (const [key, previous] of before) {
    if (!after.has(key)) changes.push({ kind: "삭제", previous });
  }
  return changes;
}

export type Metric = "행 수" | "합계" | "평균" | "최솟값" | "최댓값";

function numeric(cell: string) {
  // A grid carries display strings only. Do not coerce blanks, hex blobs, or long IDs to numbers.
  const text = cell.trim();
  if (!/^[+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?$/i.test(text)) return null;
  const value = Number(text);
  const digits = text.split(/e/i)[0]!.replace(/[+.-]/g, "").replace(/^0+|0+$/g, "");
  if (digits.length > 15 || (value === 0 && digits.length) || Math.abs(value) > Number.MAX_SAFE_INTEGER) return null;
  return value;
}

export function statistics(cells: Cell[]) {
  const values: number[] = [];
  let nulls = 0;
  for (const cell of cells) {
    if (cell === null) nulls++;
    else {
      const value = numeric(cell);
      if (value !== null) values.push(value);
    }
  }
  const total = values.reduce((sum, value) => sum + value, 0);
  return {
    nulls, numbers: values.length, excluded: cells.length - values.length - nulls,
    합계: values.length ? total : null,
    평균: values.length ? total / values.length : null,
    최솟값: values.length ? Math.min(...values) : null,
    최댓값: values.length ? Math.max(...values) : null,
  };
}

export function groupResults(grid: DbGrid, group: number, split: number | null, metric: Metric, measure: number) {
  const groups = new Map<Cell, Map<Cell, Cell[]>>();
  const headers = new Set<Cell>();
  for (const row of grid.rows) {
    const name = row[group]!;
    const column = split === null ? null : row[split]!;
    headers.add(column);
    if (headers.size > 30) return "열 그룹이 30개를 초과합니다. 다른 열을 선택하거나 조회 범위를 줄이세요.";
    const buckets = groups.get(name) ?? new Map<Cell, Cell[]>();
    const bucket = buckets.get(column) ?? [];
    bucket.push(row[measure]!);
    buckets.set(column, bucket);
    groups.set(name, buckets);
  }
  let excluded = 0;
  const columns = [...headers];
  const rows = Array.from(groups, ([label, buckets]) => ({
    label,
    values: columns.map((column) => {
      const bucket = buckets.get(column);
      if (metric === "행 수") return bucket?.length ?? 0;
      if (!bucket) return null;
      const stats = statistics(bucket);
      excluded += stats.nulls + stats.excluded;
      return stats[metric];
    }),
  }));
  return { columns, rows, excluded };
}
