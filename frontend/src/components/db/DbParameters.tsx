import { useMemo } from "react";
import type { DbParametersMap } from "../../api/studio";
import { getParameter, parameterError, parameterNames } from "./dbSql";
import "./DbParameters.css";

export function DbParameters({ sql, values, locked, onChange }: {
  sql: string;
  values: DbParametersMap;
  locked: boolean;
  onChange: (values: DbParametersMap) => void;
}) {
  const names = useMemo(() => parameterNames(sql), [sql]);
  const error = parameterError(names);
  if (error) return <p className="ss-db__warning" role="alert">{error}</p>;
  if (!names.length) return null;
  return <div className="ss-db-parameters" role="group" aria-label="SQL 파라미터">
    {names.map((name) => {
      const { type, value } = getParameter(values, name);
      return <div className="ss-db-parameters__field" key={name}>
        <code>:{name}</code>
        <div>
          <select className="ss-select" aria-label={`:${name} 형식`} value={type} disabled={locked}
            onChange={(event) => {
              const next = event.target.value as DbParametersMap[string]["type"];
              onChange({ ...values, [name]: { type: next, value: "" } });
            }}>
            <option value="text">문자열</option>
            <option value="number">숫자</option>
            <option value="date">날짜</option>
          </select>
          <input className="ss-input" aria-label={`:${name} 값`} type={type === "date" ? "date" : "text"}
            inputMode={type === "number" ? "decimal" : undefined} autoComplete="off" spellCheck={false}
            value={value} maxLength={type === "number" ? 64 : 2000} disabled={locked}
            placeholder={type === "number" ? "예: 42" : "값 입력"}
            onChange={(event) => onChange({ ...values, [name]: { type, value: event.target.value } })} />
        </div>
      </div>;
    })}
  </div>;
}
