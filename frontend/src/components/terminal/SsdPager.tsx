import { Button } from "../ui/Button";

interface Props {
  label: string;
  count: number;
  size: number;
  start: number;
  disabled?: boolean;
  onChange: (start: number) => void;
}

export function SsdPager({ label, count, size, start, disabled, onChange }: Props) {
  if (count <= size) return null;
  const pages = Math.ceil(count / size);
  const current = start / size + 1;
  return <div className="ss-vm-dock__row">
    <span>{label} {start + 1}–{Math.min(start + size, count)} / {count}</span>
    <Button size="sm" disabled={disabled || !start} onClick={() => onChange(start - size)}>이전 {label}</Button>
    <input type="number" aria-label={label + " 페이지"} className="ss-input" style={{ width: "6em" }}
      disabled={disabled} min={1} max={pages} key={current} defaultValue={current}
      onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); e.currentTarget.blur(); } }}
      onBlur={(event) => {
        const n = event.target.valueAsNumber;
        if (Number.isInteger(n) && n >= 1 && n <= pages && n !== current) onChange((n - 1) * size);
        else event.target.value = String(current);
      }} />
    <span>/ {pages}</span>
    <Button size="sm" disabled={disabled || current === pages} onClick={() => onChange(start + size)}>다음 {label}</Button>
  </div>;
}
