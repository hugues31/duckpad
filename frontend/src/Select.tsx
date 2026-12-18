import { createElement, type ComponentProps } from "react";
import { useT } from "./i18n";

/** Native selection with a truncatable label in customizable-select browsers. */
export default function Select({
  children,
  onKeyDown,
  ...props
}: ComponentProps<"select">) {
  return (
    <select
      {...props}
      onKeyDown={(event) => {
        // Escape dismisses the picker before an enclosing dialog.
        if (
          event.key === "Escape" &&
          CSS.supports("appearance", "base-select") &&
          event.currentTarget.matches(":open")
        ) {
          event.stopPropagation();
        }
        onKeyDown?.(event);
      }}
    >
      {!props.multiple && props.size === undefined && (
        <button type="button" className="select-trigger">
          {/* React's DOM types do not yet include selectedcontent. */}
          {createElement("selectedcontent", { className: "select-value" })}
        </button>
      )}
      {children}
    </select>
  );
}

/**
 * The options a select of stored values adds before its own, so that it never
 * shows a value it does not store: "Choose…" while none is stored, and a
 * stored value its options do not offer, marked unavailable. Choosing any
 * offered option stores it.
 */
export function StoredValueOptions({
  value,
  options,
}: {
  value: string | undefined;
  options: string[];
}) {
  const t = useT();
  if (value === undefined) return <option value="">{t("chooseValue")}</option>;
  return options.includes(value) ? null : (
    <option value={value} disabled>
      {value} · {t("unavailableValue")}
    </option>
  );
}
