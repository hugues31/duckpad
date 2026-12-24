import { CornerDownRight } from "lucide-react";
import type { ReactNode } from "react";
import type { InheritedDescription } from "./columnDocumentation";
import Filled from "./Filled";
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
  return (
    <small className="inherited-from">
      <CornerDownRight size={12} aria-hidden="true" />
      <span>
        <Filled
          text={t(
            origin.column ? "inheritedDefinitionColumn" : "inheritedDefinition",
          )}
          values={{
            node: link(origin.source),
            column: <code>{origin.column}</code>,
          }}
        />
      </span>
    </small>
  );
}
