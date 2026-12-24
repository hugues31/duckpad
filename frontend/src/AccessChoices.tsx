import { useId } from "react";
import type { LucideIcon } from "lucide-react";

export interface AccessChoice<Value extends string> {
  value: Value;
  Icon: LucideIcon;
  label: string;
  hint?: string;
}

/** What a token or an app may open, one card per choice. */
export default function AccessChoices<Value extends string>({
  legend,
  choices,
  value,
  onChange,
  disabled,
}: {
  legend: string;
  choices: AccessChoice<Value>[];
  value: Value;
  onChange: (value: Value) => void;
  disabled?: boolean;
}) {
  const id = useId();
  return (
    <fieldset className="field job-scope" disabled={disabled}>
      <legend>{legend}</legend>
      <div className="scope-choices">
        {choices.map(({ value: choice, Icon, label, hint }) => (
          <label className="branch-revision" key={choice}>
            <input
              type="radio"
              name={id}
              checked={value === choice}
              onChange={() => onChange(choice)}
              aria-label={label}
              aria-describedby={hint && `${id}-${choice}`}
            />
            <Icon size={16} aria-hidden="true" />
            <span>
              <strong>{label}</strong>
              {hint && <small id={`${id}-${choice}`}>{hint}</small>}
            </span>
          </label>
        ))}
      </div>
    </fieldset>
  );
}
