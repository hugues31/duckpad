import { BadgeCheck } from "lucide-react";
import { api } from "./api";
import { useT } from "./i18n";
import { useResource } from "./useApiResource";

type Named = { id: string; name: string };

/** The published datasets whose data a run replaces, named before someone confirms it. */
export function ReplacedDatasetNames({ datasets }: { datasets: Named[] }) {
  const t = useT();
  if (!datasets.length) return null;
  return (
    <div className="notice replaced-datasets">
      <BadgeCheck size={15} aria-hidden="true" />
      <div>
        {t(
          datasets.length === 1
            ? "runReplacesDatasetOne"
            : "runReplacesDatasetMany",
        )}
        <ul>
          {datasets.map((dataset) => (
            <li key={dataset.id}>{dataset.name}</li>
          ))}
        </ul>
      </div>
    </div>
  );
}

/** The same, asked to the server for the runs about to be launched. */
export default function ReplacedDatasets({ paths }: { paths: string[] }) {
  const { data, error } = useResource<Named[]>(
    paths.length ? JSON.stringify(paths) : null,
    async (signal) => {
      const answers = await Promise.all(
        paths.map((path) => api<Named[]>(path, { signal })),
      );
      return [
        ...new Map(
          answers.flat().map((dataset) => [dataset.id, dataset]),
        ).values(),
      ];
    },
  );
  if (error)
    return (
      <p className="notice error" role="alert">
        {error}
      </p>
    );
  return data && <ReplacedDatasetNames datasets={data} />;
}
