import {
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { Check, ChevronDown } from "lucide-react";
import { useT } from "./i18n";
import { useActiveOption } from "./Search";

export interface ComboboxOption {
  key: string;
  /** What the closed field shows, and the text a search matches. */
  label: string;
  /** The main text in the list, when it differs from the label. */
  name?: string;
  /** A secondary text, such as a column type or a node's component. */
  detail?: string;
}

// A long list shows its first choices; searching reaches the others.
const LISTED = 100;

/** Whether a text contains every word of a search, whatever their case. */
export function matchesWords(text: string, query: string) {
  const lower = text.toLocaleLowerCase();
  return query
    .toLocaleLowerCase()
    .split(/\s+/)
    .every((word) => lower.includes(word));
}

/**
 * A choice among many named things, such as the columns of a table: the field
 * shows the choice, and opens a list that typing narrows. The list stays in
 * the page flow, so no scrolling panel clips it.
 */
export default function Combobox({
  label,
  value,
  options,
  onSelect,
  placeholder,
  icon,
  compact = false,
  initiallyOpen = false,
  disabled = false,
  empty,
  hint,
}: {
  /** The accessible name of the field and of its list. */
  label: string;
  value: string;
  options: ComboboxOption[];
  onSelect: (key: string) => void;
  placeholder?: string;
  /** A leading icon, such as a search glass or a loading spinner. */
  icon?: ReactNode;
  /** One line per choice, with its detail beside the name. */
  compact?: boolean;
  /** Open at once and take the focus: the list is what the user came for. */
  initiallyOpen?: boolean;
  disabled?: boolean;
  /** Said in place of the list when nothing matches. */
  empty?: string;
  /** Said under the closed field while nothing is chosen. */
  hint?: string;
}) {
  const t = useT();
  const id = useId();
  const root = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const [open, setOpen] = useState(initiallyOpen);
  // A list opened at the bottom of a scrolling panel comes into view.
  useLayoutEffect(() => {
    if (open) root.current?.scrollIntoView?.({ block: "nearest" });
  }, [open]);
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);
  const selected = options.find((option) => option.key === value);
  const matches = query.trim()
    ? options.filter((option) => matchesWords(option.label, query))
    : options;
  const shown = matches.slice(0, LISTED);
  const index = Math.min(active, Math.max(0, shown.length - 1));
  const list = useActiveOption(index, open);
  const show = (next: boolean) => {
    setOpen(next);
    setQuery("");
    // Start from the current choice, so arrows move from it.
    const at = options.findIndex((option) => option.key === value);
    setActive(next && at >= 0 && at < LISTED ? at : 0);
  };
  const choose = (key: string) => {
    onSelect(key);
    setOpen(false);
    setQuery("");
  };
  return (
    <div
      ref={root}
      className={`combobox${open ? " open" : ""}${compact ? " compact" : ""}`}
      onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget)) show(false);
      }}
    >
      <div
        className="search"
        onMouseDown={(event) => {
          // The whole box toggles the list, like a select.
          if (event.target === input.current || disabled) return;
          event.preventDefault();
          input.current?.focus();
          show(!open);
        }}
      >
        {icon}
        <input
          ref={input}
          autoFocus={initiallyOpen}
          role="combobox"
          aria-label={label}
          aria-autocomplete="list"
          aria-expanded={open}
          aria-controls={open ? id : undefined}
          aria-activedescendant={
            open && shown.length ? `${id}-${index}` : undefined
          }
          maxLength={200}
          disabled={disabled}
          placeholder={selected?.label || placeholder}
          value={open ? query : selected?.label || ""}
          // Typing replaces the choice the closed field shows.
          onFocus={(event) => event.currentTarget.select()}
          onClick={() => {
            if (!open) show(true);
          }}
          onChange={(event) => {
            if (!open) show(true);
            setQuery(event.target.value);
            setActive(0);
          }}
          onKeyDown={(event) => {
            if (event.key === "Escape" && open) {
              // Close the list before an enclosing dialog.
              event.stopPropagation();
              show(false);
            } else if (["ArrowDown", "ArrowUp"].includes(event.key)) {
              event.preventDefault();
              if (!open) return show(true);
              const step = event.key === "ArrowDown" ? 1 : -1;
              setActive(
                (index + step + shown.length) % Math.max(1, shown.length),
              );
            } else if (event.key === "Enter" && open) {
              // Never submit a form while choosing.
              event.preventDefault();
              if (shown.length) choose(shown[index].key);
            }
          }}
        />
        {!open && selected?.detail && compact && (
          <small className="combobox-detail">{selected.detail}</small>
        )}
        <ChevronDown size={16} className="combobox-chevron" />
      </div>
      {open && (
        <div className="combobox-list">
          <div id={id} role="listbox" aria-label={label} ref={list}>
            {shown.map((option, i) => (
              <div
                key={option.key}
                id={`${id}-${i}`}
                role="option"
                aria-selected={option.key === value}
                className={i === index ? "active" : undefined}
                title={option.key}
                onMouseDown={(event) => event.preventDefault()}
                onMouseMove={() => i !== index && setActive(i)}
                onClick={() => choose(option.key)}
              >
                <Check size={14} aria-hidden="true" />
                <span>
                  <strong>{option.name ?? option.label}</strong>
                  {option.detail && <small>{option.detail}</small>}
                </span>
              </div>
            ))}
          </div>
          {matches.length > shown.length ? (
            <p className="search-status" role="status">
              {t("comboboxMore").replace(
                "{count}",
                (matches.length - shown.length).toLocaleString(),
              )}
            </p>
          ) : (
            !shown.length && (
              <p className="search-status" role="status">
                {empty ?? t("noSearchResults")}
              </p>
            )
          )}
        </div>
      )}
      {hint && !value && !open && <small className="muted">{hint}</small>}
    </div>
  );
}
