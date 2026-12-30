import { ChevronDown, ChevronRight, Table2 } from "lucide-react";
import { memo } from "react";

export const DbTableButton = memo(function DbTableButton({ name, table, open, disabled, onOpen }: {
  name: string;
  table: string;
  open: boolean;
  disabled?: boolean;
  onOpen: (table: string) => void;
}) {
  return <button type="button" className="ss-db__tree-entry" disabled={disabled} aria-expanded={open}
    onClick={() => onOpen(table)}>
    {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
    <Table2 size={14} aria-hidden />{name}
  </button>;
});
