import { CornerDownRight } from "lucide-react";
import type { ReactNode } from "react";
import type { InheritedDescription } from "./columnDocumentation";
import { useT } from "./i18n";

/**
 * Where an inherited column definition was written. `link` wraps the name of
 * that node, so each page leads to it in its own way.
 */
export default function InheritedFrom({
  origin,
  link,
}: {
  origin: InheritedDescription;
  link: (name: string) => ReactNode;
}) {
  const t = useT();
  const sentence = t(
    origin.column ? "inheritedDefinitionColumn" : "inheritedDefinition",
  );
  return (
    <small className="inherited-from">
      <CornerDownRight size={12} aria-hidden="true" />
      <span>
        {sentence
          .split(/(\{node\}|\{column\})/)
          .map((part, index) =>
            part === "{node}" ? (
              <span key={index}>{link(origin.source)}</span>
            ) : part === "{column}" ? (
              <code key={index}>{origin.column}</code>
            ) : (
              part
            ),
          )}
      </span>
    </small>
  );
}
