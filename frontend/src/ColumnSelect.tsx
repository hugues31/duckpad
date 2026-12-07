import { useMemo } from "react";
import Combobox, { type ComboboxOption } from "./Combobox";
import { useT } from "./i18n";
import type { Column } from "./types";

/** The choice of one column of an input, searched by name. */
export default function ColumnSelect({
  label,
  value,
  columns,
  onChange,
  leading,
}: {
  label: string;
  value: string;
  columns: readonly Column[];
  onChange: (column: string) => void;
  /** Choices listed before the columns, such as every row for a count. */
  leading?: ComboboxOption[];
}) {
  const t = useT();
  const options = useMemo(() => {
    const listed = [
      ...(leading || []),
      ...columns.map((column) => ({
        key: column.name,
        label: column.name,
        detail: column.type,
      })),
    ];
    // A saved name the input lacks stays visible.
    return value && !listed.some((option) => option.key === value)
      ? [{ key: value, label: value }, ...listed]
      : listed;
  }, [columns, leading, value]);
  return (
    <Combobox
      compact
      label={label}
      value={value}
      options={options}
      onSelect={onChange}
      placeholder={t("chooseColumn")}
    />
  );
}
