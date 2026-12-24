import { Fragment, type ReactNode } from "react";

/** A translated text whose `{name}` placeholders become elements. */
export default function Filled({
  text,
  values,
}: {
  text: string;
  values: Record<string, ReactNode>;
}) {
  return text.split(/(\{\w+\})/).map((part, index) => {
    const name = /^\{(\w+)\}$/.exec(part)?.[1];
    return (
      <Fragment key={index}>
        {name && Object.hasOwn(values, name) ? values[name] : part}
      </Fragment>
    );
  });
}
