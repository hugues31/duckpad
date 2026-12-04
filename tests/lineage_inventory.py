"""DuckDB 2.0 SELECT constructs in the extended differential inventory."""

INPUTS = {
    "items": (
        "SELECT id::INT AS id, k::INT AS k, v::DOUBLE AS v, s::VARCHAR AS s, d::DATE AS d, "
        "l::INT[] AS l, st::STRUCT(a INT, b VARCHAR) AS st, ts::TIMESTAMP AS ts FROM (VALUES "
        "(1, 7, 1.5, 'a', '2024-01-01', [1,2], {'a':1,'b':'x'}, '2024-01-01 10:00'),"
        "(2, 7, NULL, 'b', '2024-01-02', [], {'a':2,'b':'y'}, '2024-01-01 11:00'),"
        "(3, 9, 2.5, 'a', '2024-02-01', NULL, NULL, '2024-01-02 09:00'),"
        "(4, NULL, 3.0, NULL, '2024-02-03', [3], {'a':NULL,'b':'z'}, '2024-01-03 08:00'),"
        "(5, 9, 2.5, 'c', '2024-03-01', [2,2], {'a':5,'b':'x'}, '2024-01-04 12:00')"
        ") t(id, k, v, s, d, l, st, ts)"
    ),
    "other": (
        "SELECT k::INT AS k, label, w::INT AS w FROM (VALUES "
        "(7,'x',10),(9,'y',20),(7,'z',30),(NULL,'n',40),(8,'q',50)) t(k, label, w)"
    ),
}


def inputs(duplicates):
    if not duplicates:
        return INPUTS
    # Exact duplicate occurrences: equal rows must still map to their own occurrence.
    return {
        "items": INPUTS["items"]
        .replace(
            "(2, 7, NULL",
            "(1, 7, 1.5, 'a', '2024-01-01', [1,2], {'a':1,'b':'x'}, '2024-01-01 10:00'),(2, 7, NULL",
        )
        .replace(
            "'2024-01-04 12:00')",
            "'2024-01-04 12:00'),(5, 9, 2.5, 'c', '2024-03-01', [2,2], {'a':5,'b':'x'}, '2024-01-04 12:00')",
        ),
        "other": INPUTS["other"].replace("(9,'y',20)", "(9,'y',20),(9,'y',20)"),
    }


ITEMS, OTHER = "items", "other"

RAW = {
    "select-list": [
        f"SELECT * FROM {ITEMS}",
        f"SELECT * EXCLUDE (l, st) FROM {ITEMS}",
        f"SELECT * REPLACE (v * 2 AS v) FROM {ITEMS}",
        f"SELECT * RENAME (k AS key) FROM {ITEMS}",
        f"SELECT COLUMNS('^(id|k)$') + 1 FROM {ITEMS}",
        f"SELECT COLUMNS(lambda c: c IN ('id', 'v')) FROM {ITEMS}",
        f"SELECT min(COLUMNS(* EXCLUDE (l, st))) FROM {ITEMS}",
        f"SELECT coalesce(*COLUMNS(['v', 'k'])) AS c FROM {ITEMS}",
        f"FROM {ITEMS} SELECT id, s",
        f"FROM {ITEMS}",
        f"SELECT id, k FROM {ITEMS} ORDER BY ALL",
        f"SELECT k, sum(id) AS t FROM {ITEMS} GROUP BY ALL ORDER BY ALL",
        f"SELECT id, v FROM {ITEMS} ORDER BY v DESC NULLS LAST, id",
        f"SELECT id FROM {ITEMS} LIMIT 40 PERCENT",
        f"SELECT id FROM {ITEMS} ORDER BY id OFFSET 2",
        f"SELECT id, k AS kk, kk + 1 AS k2 FROM {ITEMS}",
        f"SELECT id, k FROM {ITEMS} ORDER BY #2, #1",
        f"SELECT id FROM {ITEMS} LIMIT 2",
        f"SELECT DISTINCT s FROM {ITEMS}",
        f'SELECT id AS "My Col", s AS "select" FROM {ITEMS}',
        f"SELECT id, id AS id2, id + id AS twice FROM {ITEMS}",
        f"SELECT 42 AS answer, 'x' AS lit FROM {ITEMS}",
        "SELECT 42 AS answer",
        f"SELECT id FROM {ITEMS} WHERE false",
        f"SELECT count(*) AS n FROM {ITEMS} WHERE false",
        f"SELECT id FROM {ITEMS} LIMIT 0",
        f"SELECT st.* FROM {ITEMS}",
        f"SELECT i.* EXCLUDE (l), o.label FROM {ITEMS} i JOIN {OTHER} o USING (k) ORDER BY ALL",
    ],
    "scalar": [
        f"SELECT id, CASE WHEN k = 7 THEN v ELSE -1 END AS c FROM {ITEMS}",
        f"SELECT id, coalesce(v, k, 0) AS c FROM {ITEMS}",
        f"SELECT id, nullif(k, 7) AS c, if(v > 2, 'hi', 'lo') AS h FROM {ITEMS}",
        f"SELECT id, try_cast(s AS INT) AS c, k::VARCHAR AS t, CAST(v AS DECIMAL(10,2)) AS dec FROM {ITEMS}",
        f"SELECT id, s || '-' || k AS c, concat_ws('/', s, k) AS w FROM {ITEMS}",
        f"SELECT id, [id, k] AS lst, {{'x': id, 'y': s}} AS rec, map(['a'], [k]) AS m FROM {ITEMS}",
        f"SELECT id, list_transform(l, lambda x: x * 10) AS t, list_filter(l, lambda x: x > 1) AS f FROM {ITEMS}",
        f"SELECT id, [x + 1 FOR x IN l IF x > 1] AS c FROM {ITEMS}",
        f"SELECT id, l[1] AS first, l[1:1] AS sl, len(l) AS n, list_sum(l) AS total FROM {ITEMS}",
        f"SELECT id, s.upper() AS up, s[1] AS ch FROM {ITEMS}",
        f"SELECT id, regexp_extract(s, '[a-z]') AS r, s LIKE 'a%' AS lk, s ILIKE 'A%' AS ilk, s GLOB 'a*' AS g, s SIMILAR TO 'a|b' AS sim FROM {ITEMS}",
        f"SELECT id, d + INTERVAL 1 DAY AS nxt, date_trunc('month', d) AS m, strftime(d, '%Y/%m') AS f, year(d) AS y, datediff('day', DATE '2024-01-01', d) AS dd FROM {ITEMS}",
        f"SELECT id, greatest(id, k) AS g, least(v, 2) AS l2, abs(k - 8) AS a, round(v, 0) AS r, id % 2 AS m, id // 2 AS q FROM {ITEMS}",
        f"SELECT id, k IN (7, 8) AS isin, k BETWEEN 6 AND 8 AS btw, v IS NULL AS vn FROM {ITEMS}",
        f"SELECT id, hash(s) AS h, md5(s) AS m FROM {ITEMS}",
        f"SELECT id, s COLLATE NOCASE AS c FROM {ITEMS} ORDER BY c, id",
        f"SELECT id, json_object('id', id, 's', s) AS o, ('{{\"a\": ' || id || '}}')::JSON ->> 'a' AS j FROM {ITEMS}",
        f"SELECT id, list_reduce(l, lambda a, b: a + b) AS r FROM {ITEMS} WHERE len(l) > 0",
        f"SELECT id, st.a + 1 AS a1, st['b'] AS b FROM {ITEMS}",
        f"SELECT id, struct_pack(k := k, s := s) AS sp, row(id, k) AS rw FROM {ITEMS}",
        f"SELECT id, CASE s WHEN 'a' THEN 1 WHEN 'b' THEN 2 END AS c FROM {ITEMS}",
        f"SELECT id, list_contains(l, 2) AS has2, array_length(l) AS al, list_aggregate(l, 'max') AS mx FROM {ITEMS}",
        f"SELECT id, string_split(s || ',z', ',') AS parts FROM {ITEMS}",
        f"SELECT id, epoch_ms(ts) AS e, ts::DATE AS dt, extract(hour FROM ts) AS h FROM {ITEMS}",
        f"SELECT id, s::ENUM('a', 'b', 'c') AS e FROM {ITEMS}",
        f"SELECT id, v::DECIMAL(18,3) * 3 AS dec, id::HUGEINT * 1000000000000 AS big FROM {ITEMS}",
        f"SELECT id, format('{{}}-{{}}', s, k) AS f, printf('%d', id) AS p FROM {ITEMS}",
        f"SELECT id, 'NaN'::DOUBLE AS nan, v / 0 AS inf FROM {ITEMS}",
        f"SELECT id, s::BLOB AS b, MAP {{'a': id}} AS m, (MAP {{'a': id}})['a'] AS ma FROM {ITEMS}",
        f"SELECT id, union_value(num := id) AS u, [id, id]::INT[2] AS arr FROM {ITEMS}",
        f"SELECT id, ts::TIMESTAMPTZ AS tz, ts - TIMESTAMP '2024-01-01' AS since FROM {ITEMS}",
        f"SELECT id, CASE WHEN v IS NULL THEN (SELECT max(w) FROM {OTHER}) ELSE v END AS c FROM {ITEMS}",
        f"SELECT id, list_sort(l) AS srt, list_distinct(l) AS dst, flatten([l, [id]]) AS fl FROM {ITEMS}",
        f"SELECT id, starts_with(s, 'a') AS sw, length(s) AS ln, lpad(s, 3, '*') AS lp, replace(s, 'a', 'A') AS rp FROM {ITEMS}",
    ],
    "where": [
        f"SELECT id FROM {ITEMS} WHERE s LIKE 'a%' OR k > 8",
        f"SELECT id FROM {ITEMS} WHERE v > 2 AND s IS NOT NULL",
        f"SELECT id FROM {ITEMS} WHERE k NOT IN (7)",
        f"SELECT id FROM {ITEMS} WHERE list_contains(l, 2)",
        f"SELECT id FROM {ITEMS} WHERE st.a > 1",
        f"SELECT id FROM {ITEMS} WHERE coalesce(v, 0) < 2",
        f"SELECT id FROM {ITEMS} WHERE d BETWEEN DATE '2024-01-02' AND DATE '2024-02-28'",
        f"SELECT id, s FROM {ITEMS} WHERE s IN ('a', 'c') ORDER BY id DESC",
    ],
    "joins": [
        f"SELECT i.id, o.label FROM {ITEMS} i, {OTHER} o WHERE i.k = o.k ORDER BY 1, 2",
        f"SELECT a.id AS x, b.id AS y FROM {ITEMS} a JOIN {ITEMS} b ON a.k = b.k AND a.id < b.id ORDER BY 1, 2",
        f"SELECT * FROM {ITEMS} JOIN {OTHER} USING (k) ORDER BY id, label",
        f"SELECT * FROM {ITEMS} NATURAL JOIN {OTHER} ORDER BY id, label",
        f"SELECT i.id, o.label FROM {ITEMS} i LEFT JOIN {OTHER} o ON i.k = o.k OR o.w = 50 ORDER BY 1, 2",
        f"SELECT i.id, o.label FROM {ITEMS} i JOIN {OTHER} o ON i.k < o.k ORDER BY 1, 2",
        f"SELECT a.id, o.label, b.s FROM {ITEMS} a JOIN {OTHER} o ON a.k = o.k JOIN {ITEMS} b ON b.id = a.id + 1 ORDER BY 1, 2",
        f"SELECT i.id, o.label FROM {ITEMS} i LEFT JOIN {OTHER} o ON i.k = o.k WHERE o.label IS NULL ORDER BY 1",
        f"SELECT k, i.id, o.label FROM {ITEMS} i FULL JOIN {OTHER} o USING (k) ORDER BY ALL",
        f"SELECT i.id, o.label FROM {ITEMS} i ASOF JOIN {OTHER} o ON i.id * 10 >= o.w ORDER BY 1",
        f"SELECT i.id, x.label FROM {ITEMS} i JOIN (SELECT k, label FROM {OTHER} WHERE w > 10) x ON i.k = x.k ORDER BY 1, 2",
        f"SELECT i.id, o.label FROM {ITEMS} i JOIN {OTHER} o ON i.k = o.k AND o.w > 15 ORDER BY 1, 2",
        f"SELECT i.id, o.label FROM {ITEMS} i LEFT JOIN {OTHER} o ON i.k = o.k AND i.v > 2 ORDER BY 1, 2",
        f"SELECT i.id, o.label FROM {ITEMS} i JOIN {OTHER} o ON i.k IS NOT DISTINCT FROM o.k ORDER BY 1, 2",
        f"SELECT i.id, v.tag FROM {ITEMS} i JOIN (VALUES (7, 'seven'), (9, 'nine')) v(k, tag) ON i.k = v.k ORDER BY 1",
        f"SELECT i.id, o.label FROM {ITEMS} i CROSS JOIN {OTHER} o WHERE o.w < 25 ORDER BY 1, 2",
        f"SELECT i.id FROM {ITEMS} i WHERE EXISTS (SELECT 1 FROM {OTHER} o WHERE o.k = i.k AND o.w > 15) ORDER BY 1",
        f"SELECT i.id, o.label FROM {ITEMS} i LEFT JOIN {OTHER} o ON i.k = o.k ORDER BY i.id, o.label LIMIT 3",
        f"SELECT i.id, o.label, o.w FROM {ITEMS} i JOIN {OTHER} o ON o.w BETWEEN i.id * 5 AND i.id * 10 ORDER BY 1, 2",
        f"SELECT i.id, o.label FROM {ITEMS} i ASOF LEFT JOIN {OTHER} o ON i.k = o.k AND i.id * 10 >= o.w ORDER BY 1",
    ],
    "aggregates": [
        f"SELECT k, string_agg(s, ',' ORDER BY id DESC) AS ss FROM {ITEMS} GROUP BY k ORDER BY k",
        f"SELECT k, list(id ORDER BY id DESC) AS ids FROM {ITEMS} GROUP BY k ORDER BY k",
        f"SELECT k, first(s ORDER BY id DESC) AS f FROM {ITEMS} GROUP BY k ORDER BY k",
        f"SELECT k, count(*) FILTER (WHERE v > 2) AS c, sum(id) FILTER (WHERE s = 'a') AS t FROM {ITEMS} GROUP BY k ORDER BY k",
        f"SELECT sum(DISTINCT k) AS sd, avg(DISTINCT k) AS ad FROM {ITEMS}",
        f"SELECT median(v) AS med, quantile_cont(v, 0.25) AS q FROM {ITEMS}",
        f"SELECT k, arg_min(s, v) AS am, min_by(id, v) AS mb FROM {ITEMS} GROUP BY k ORDER BY k",
        f"SELECT bool_and(v > 1) AS ba, bool_or(k = 9) AS bo FROM {ITEMS}",
        f"SELECT k, max(id) - min(id) AS spread FROM {ITEMS} GROUP BY k ORDER BY k",
        f"SELECT k, count(DISTINCT s) FILTER (WHERE id > 1) AS c FROM {ITEMS} GROUP BY k ORDER BY k",
        f"SELECT k, sum(id) AS t FROM {ITEMS} GROUP BY k HAVING max(v) > 2 ORDER BY k",
        f"SELECT k, sum(id) * 1.0 / sum(sum(id)) OVER () AS share FROM {ITEMS} GROUP BY k ORDER BY k",
        f"SELECT s, count(*) AS n FROM {ITEMS} GROUP BY s ORDER BY n DESC, s NULLS FIRST",
        f"SELECT year(d) AS y, month(d) AS m, sum(v) AS t FROM {ITEMS} GROUP BY y, m ORDER BY ALL",
        f"SELECT k, list_distinct(list(s)) AS ds, histogram(s) AS h FROM {ITEMS} GROUP BY k ORDER BY k",
        f"SELECT any_value(s) AS a, count(v) AS cv, count(*) AS c FROM {ITEMS}",
        f"SELECT corr(id, v) AS c, regr_slope(v, id) AS sl, stddev_samp(v) AS sd FROM {ITEMS}",
        f"SELECT k, string_agg(DISTINCT s, '|' ORDER BY s) AS d FROM {ITEMS} GROUP BY k ORDER BY k",
        f"SELECT max(st.a) AS m, sum(len(l)) AS n FROM {ITEMS}",
        f"SELECT k, count(*) AS n FROM {ITEMS} WHERE v IS NOT NULL GROUP BY k HAVING count(*) > 1",
        f"SELECT k, mode(s) AS m, approx_quantile(id, 0.5) AS aq FROM {ITEMS} GROUP BY k ORDER BY k",
        f"SELECT k, product(id) AS p, geomean(id) AS g FROM {ITEMS} GROUP BY k ORDER BY k",
        f"SELECT o.label, sum(i.v) AS t FROM {ITEMS} i JOIN {OTHER} o ON i.k = o.k GROUP BY o.label ORDER BY 1",
        f"SELECT k, count(*) AS n FROM (SELECT * FROM {ITEMS} WHERE id > 1) GROUP BY k ORDER BY k",
        f"SELECT k, sum(v) AS t FROM {ITEMS} GROUP BY k ORDER BY t DESC NULLS LAST LIMIT 1",
        f"SELECT k, bit_xor(id) AS bx, string_agg(s) AS sa FROM {ITEMS} GROUP BY k ORDER BY k",
        f"SELECT k, s, count(*) AS n, sum(count(*)) OVER (PARTITION BY k) AS kt FROM {ITEMS} GROUP BY k, s ORDER BY ALL",
        f"SELECT k, s FROM {ITEMS} GROUP BY k, s HAVING count(*) = 1 ORDER BY ALL",
        f"SELECT i.k, count(DISTINCT o.label) AS n FROM {ITEMS} i LEFT JOIN {OTHER} o USING (k) GROUP BY i.k ORDER BY 1",
        f"SELECT k % 2 AS parity, sum(v) AS t FROM {ITEMS} GROUP BY k % 2 ORDER BY 1",
        f"SELECT k, avg(v) AS a, sum(v) / count(v) AS manual FROM {ITEMS} GROUP BY k ORDER BY k",
        f"SELECT k, max(v) AS m, arg_max(id, v) AS who FROM {ITEMS} GROUP BY k ORDER BY k",
        f"SELECT k, list(st) AS sts, list(l) AS ls FROM {ITEMS} GROUP BY k ORDER BY k",
        f"SELECT count(*) AS n, count(DISTINCT k) AS dk, min(d) AS first_day, max(ts) AS last_ts FROM {ITEMS}",
    ],
    "windows": [
        f"SELECT id, sum(v) OVER (ORDER BY id ROWS BETWEEN 1 PRECEDING AND 1 FOLLOWING) AS ms FROM {ITEMS} ORDER BY id",
        f"SELECT id, sum(id) OVER (ORDER BY d RANGE BETWEEN INTERVAL 31 DAYS PRECEDING AND CURRENT ROW) AS r FROM {ITEMS} ORDER BY id",
        f"SELECT id, count(*) OVER (ORDER BY k GROUPS BETWEEN 1 PRECEDING AND CURRENT ROW) AS g FROM {ITEMS} ORDER BY id",
        f"SELECT id, sum(id) OVER (ORDER BY id ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING EXCLUDE CURRENT ROW) AS others FROM {ITEMS} ORDER BY id",
        f"SELECT id, count(*) OVER () AS n FROM {ITEMS} ORDER BY id",
        f"SELECT id, ntile(2) OVER (ORDER BY id) AS t, percent_rank() OVER (ORDER BY v) AS pr, cume_dist() OVER (ORDER BY k) AS cd FROM {ITEMS} ORDER BY id",
        f"SELECT id, lag(v, 2, 0) OVER (ORDER BY id) AS l2 FROM {ITEMS} ORDER BY id",
        f"SELECT id, list(id) OVER (PARTITION BY k ORDER BY id) AS acc FROM {ITEMS} ORDER BY id",
        f"SELECT id, string_agg(s, ',') OVER (ORDER BY id ROWS 1 PRECEDING) AS sa FROM {ITEMS} ORDER BY id",
        f"SELECT id, median(v) OVER (PARTITION BY k) AS med FROM {ITEMS} ORDER BY id",
        f"SELECT id, first(v ORDER BY id DESC) OVER (PARTITION BY k) AS f FROM {ITEMS} ORDER BY id",
        f"SELECT id, row_number() OVER (ORDER BY v DESC NULLS LAST, id) AS rn FROM {ITEMS} ORDER BY rn",
        f"SELECT id, v - lag(v) OVER (ORDER BY id) AS delta FROM {ITEMS} ORDER BY id",
        f"SELECT id, fill(v) OVER (ORDER BY id) AS f FROM {ITEMS} ORDER BY id",
        f"SELECT id, max(v) OVER (PARTITION BY s ORDER BY id) AS m FROM {ITEMS} ORDER BY id",
        f"SELECT id, rank() OVER (PARTITION BY k ORDER BY v) AS r FROM {ITEMS} WHERE id < 5 ORDER BY id",
        f"SELECT id, lead(s, 1, 'none') OVER (PARTITION BY k ORDER BY id) AS nxt FROM {ITEMS} ORDER BY id",
        f"SELECT id, sum(v) OVER (ORDER BY v) AS running FROM {ITEMS} ORDER BY id",
        f"SELECT id, quantile_disc(v, 0.5) OVER (ORDER BY id ROWS BETWEEN 2 PRECEDING AND CURRENT ROW) AS q FROM {ITEMS} ORDER BY id",
        f"SELECT * EXCLUDE (l, st) FROM {ITEMS} QUALIFY sum(v) OVER (PARTITION BY k) > 3 ORDER BY id",
        f"SELECT id, row_number() OVER () AS rn FROM {ITEMS}",
        f"SELECT id, nth_value(s, 2) OVER (ORDER BY id ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING) AS second FROM {ITEMS} ORDER BY id",
        f"SELECT id, avg(v) OVER (PARTITION BY k ORDER BY id ROWS BETWEEN CURRENT ROW AND UNBOUNDED FOLLOWING) AS fwd FROM {ITEMS} ORDER BY id",
        f"SELECT i.id, o.label, row_number() OVER (PARTITION BY i.k ORDER BY o.w DESC) AS rn FROM {ITEMS} i JOIN {OTHER} o USING (k) ORDER BY 1, 2",
        f"SELECT id, k, dense_rank() OVER (ORDER BY k) AS dr FROM {ITEMS} QUALIFY dr <= 2 ORDER BY id",
        f"SELECT id, sum(v) FILTER (WHERE s = 'a') OVER (ORDER BY id) AS fa FROM {ITEMS} ORDER BY id",
        f"SELECT id, count(DISTINCT s) OVER (PARTITION BY k) AS c FROM {ITEMS} ORDER BY id",
        f"SELECT id, max(id) OVER (PARTITION BY k) - id AS gap FROM {ITEMS} ORDER BY id",
    ],
    "subqueries": [
        f"SELECT id FROM {ITEMS} WHERE k NOT IN (SELECT k FROM {OTHER} WHERE w > 25)",
        f"SELECT id FROM {ITEMS} i WHERE NOT EXISTS (SELECT 1 FROM {OTHER} o WHERE o.k = i.k)",
        f"SELECT id FROM {ITEMS} WHERE k = ANY (SELECT k FROM {OTHER})",
        f"SELECT id FROM {ITEMS} WHERE v > ALL (SELECT w / 10 FROM {OTHER} WHERE k = 7)",
        f"SELECT id, (SELECT max(w) FROM {OTHER}) AS mx FROM {ITEMS} ORDER BY id",
        f"SELECT id, ARRAY(SELECT label FROM {OTHER} o WHERE o.k = i.k ORDER BY label) AS labels FROM {ITEMS} i ORDER BY id",
        f"SELECT id, EXISTS (SELECT 1 FROM {OTHER} o WHERE o.k = i.k) AS has FROM {ITEMS} i ORDER BY id",
        f"SELECT id, k IN (SELECT k FROM {OTHER}) AS member FROM {ITEMS} ORDER BY id",
        f"SELECT k, count(*) AS n FROM {ITEMS} GROUP BY k HAVING count(*) >= (SELECT count(*) FROM {OTHER} WHERE label = 'x')",
        f"SELECT id FROM {ITEMS} WHERE v > (SELECT avg(v) FROM {ITEMS})",
        f"SELECT id FROM {ITEMS} i WHERE v >= (SELECT avg(v) FROM {ITEMS} j WHERE j.k = i.k)",
        f"SELECT t.k, t.n FROM (SELECT k, count(*) AS n FROM {ITEMS} GROUP BY k) t WHERE t.n > 1",
        f"SELECT id FROM {ITEMS} WHERE k IN (7, 9) AND id IN (SELECT id FROM {ITEMS} WHERE v > 2)",
        f"SELECT id, (SELECT count(*) FROM {OTHER} o WHERE o.k = i.k) AS n FROM {ITEMS} i ORDER BY id",
        f"SELECT id, (SELECT label FROM {OTHER} o WHERE o.w = i.id * 10) AS lbl FROM {ITEMS} i ORDER BY id",
        f"SELECT id, v / (SELECT sum(v) FROM {ITEMS}) AS share FROM {ITEMS} ORDER BY id",
        f"SELECT id FROM {ITEMS} WHERE k IN (SELECT k FROM {OTHER} GROUP BY k HAVING count(*) > 1)",
        f"SELECT * FROM (SELECT id, k FROM {ITEMS} ORDER BY id DESC LIMIT 3) ORDER BY id",
    ],
    "cte": [
        f"WITH a AS (SELECT id, k FROM {ITEMS} WHERE v IS NOT NULL), b AS (SELECT k, count(*) AS n FROM a GROUP BY k) SELECT * FROM b ORDER BY k",
        f"WITH a AS (SELECT id, k FROM {ITEMS}) SELECT x.id, y.id AS other_id FROM a x JOIN a y ON x.k = y.k AND x.id < y.id ORDER BY 1, 2",
        f"WITH a AS MATERIALIZED (SELECT id * 2 AS v FROM {ITEMS}) SELECT v FROM a ORDER BY v",
        f"WITH a AS NOT MATERIALIZED (SELECT id, v FROM {ITEMS} WHERE v > 1) SELECT id, v FROM a ORDER BY id",
        "WITH RECURSIVE r(n, total) USING KEY (n) AS (SELECT 1, 0 UNION SELECT n + 1, total + n FROM r WHERE n < 3) SELECT * FROM r ORDER BY n",
        f"WITH RECURSIVE chain(id, depth) AS (SELECT id, 0 FROM {ITEMS} WHERE id = 1 UNION ALL SELECT i.id, c.depth + 1 FROM chain c JOIN {ITEMS} i ON i.id = c.id + 1) SELECT * FROM chain ORDER BY id",
        f"WITH t AS (SELECT k, avg(v) AS av FROM {ITEMS} GROUP BY k) SELECT i.id, i.v - t.av AS dev FROM {ITEMS} i JOIN t USING (k) ORDER BY id",
        f"WITH u AS (SELECT k FROM {ITEMS} UNION ALL SELECT k FROM {OTHER}) SELECT k, count(*) AS n FROM u GROUP BY k ORDER BY k",
        f"SELECT * FROM (SELECT * FROM (SELECT id, k * 2 AS k2 FROM {ITEMS}) WHERE k2 > 10) ORDER BY id",
        f"WITH a AS (SELECT id, s FROM {ITEMS}), b AS (SELECT * FROM a WHERE s = 'a') SELECT id FROM b ORDER BY id",
        f"WITH ranked AS (SELECT id, k, v, rank() OVER (ORDER BY v DESC) AS r FROM {ITEMS}) SELECT * FROM ranked WHERE r <= 2 ORDER BY id",
        "WITH RECURSIVE t(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM t WHERE n < 4) SELECT n FROM t",
    ],
    "set-ops": [
        f"SELECT k FROM {ITEMS} UNION ALL SELECT 99",
        f"SELECT k, s FROM {ITEMS} UNION SELECT k, label FROM {OTHER} ORDER BY 1, 2 LIMIT 3",
        f"SELECT k FROM {ITEMS} EXCEPT SELECT k FROM {OTHER}",
        f"SELECT id::DOUBLE AS x FROM {ITEMS} UNION ALL SELECT w FROM {OTHER}",
        f"(SELECT k FROM {ITEMS} INTERSECT SELECT k FROM {OTHER}) UNION ALL SELECT 1",
        f"SELECT k, count(*) AS n FROM {ITEMS} GROUP BY k UNION ALL SELECT k, count(*) FROM {OTHER} GROUP BY k",
        f"SELECT id, k, s FROM {ITEMS} UNION ALL BY NAME SELECT k, label FROM {OTHER}",
        f"SELECT DISTINCT k FROM {ITEMS} UNION ALL SELECT DISTINCT k FROM {OTHER}",
        f"SELECT k FROM {ITEMS} WHERE k IS NOT NULL INTERSECT ALL SELECT k FROM {OTHER}",
    ],
    "table-functions": [
        f"SELECT i.id, g.n FROM {ITEMS} i, generate_series(1, i.id % 3) g(n) ORDER BY ALL",
        f"SELECT id, u.x, u.pos FROM {ITEMS} i, unnest(i.l) WITH ORDINALITY u(x, pos) ORDER BY ALL",
        f"SELECT id, unnest(string_split(s || ',q', ',')) AS part FROM {ITEMS}",
        f"SELECT id, unnest([[1, 2], [3]], recursive := true) AS x FROM {ITEMS}",
        f"SELECT r.n, i.s FROM range(4) r(n) JOIN {ITEMS} i ON i.id = r.n ORDER BY 1",
        f"SELECT id, x FROM {ITEMS}, unnest(l) AS t(x) WHERE x > 1",
        f"SELECT k, list(x) AS xs FROM {ITEMS}, unnest(l) AS t(x) GROUP BY k ORDER BY k",
        f"SELECT id, generate_subscripts(l, 1) AS idx FROM {ITEMS}",
        f"SELECT id, unnest(l) AS x, unnest(l) * 2 AS y FROM {ITEMS}",
    ],
    "sample-limit": [
        f"SELECT id FROM {ITEMS} USING SAMPLE 60 PERCENT (bernoulli, 42)",
        f"SELECT id FROM {ITEMS} TABLESAMPLE reservoir(3 ROWS) REPEATABLE (1)",
        f"SELECT id FROM {ITEMS} USING SAMPLE 50% (system, 7)",
        f"SELECT id FROM {ITEMS} ORDER BY id LIMIT (SELECT 2)",
        f"SELECT id, v FROM {ITEMS} ORDER BY v DESC LIMIT 2",
        f"SELECT k, id FROM {ITEMS} ORDER BY k NULLS FIRST LIMIT 3",
    ],
    "pivot": [
        f"PIVOT (SELECT k, s, v FROM {ITEMS}) ON s IN ('a', 'b') USING median(v) GROUP BY k",
        f"PIVOT (SELECT k, s, id FROM {ITEMS}) ON s, k USING count(*)",
        f"UNPIVOT (SELECT k, w, w * 2 AS w2 FROM {OTHER}) ON w, w2 INTO NAME c VALUE val",
        f"SELECT * FROM (SELECT k, s, id FROM {ITEMS}) PIVOT (sum(id) FOR s IN ('a', 'b'))",
        f"PIVOT (SELECT k, s, v FROM {ITEMS}) ON s IN ('a', 'c') USING sum(v) AS total, max(v) AS top GROUP BY k ORDER BY k",
        f"PIVOT_WIDER (SELECT k, s, id FROM {ITEMS}) ON s USING first(id)",
    ],
    "modifiers": [
        f"PIVOT (SELECT k, s, v FROM {ITEMS}) ON s USING sum(v) GROUP BY k ORDER BY k LIMIT 2 OFFSET 1",
        f"PIVOT (SELECT k, s, v FROM {ITEMS}) ON s USING count(*) GROUP BY k ORDER BY a DESC NULLS LAST, k",
        f"UNPIVOT (SELECT k, w, w * 2 AS w2 FROM {OTHER}) ON w, w2 INTO NAME c VALUE val ORDER BY val DESC LIMIT 3",
        f"UNPIVOT (SELECT k, w, w * 2 AS w2 FROM {OTHER}) ON w, w2 INTO NAME c VALUE val OFFSET 2",
        f"WITH p AS (PIVOT (SELECT k, s, v FROM {ITEMS}) ON s USING sum(v) GROUP BY k ORDER BY k DESC LIMIT 2) SELECT * FROM p ORDER BY k",
        f"SELECT id, ARRAY(SELECT label FROM {OTHER} ORDER BY label) AS labels FROM {ITEMS} ORDER BY id",
        f"SELECT id, k, ARRAY(SELECT 7) AS seven FROM {ITEMS} ORDER BY id",
    ],
    "volatile": [
        f"SELECT id FROM {ITEMS} ORDER BY random()",
        f"SELECT id, random() < 2 AS always FROM {ITEMS}",
        f"SELECT id, now() - ts AS age FROM {ITEMS}",
        f"SELECT k, sum(random()) AS noise FROM {ITEMS} GROUP BY k",
    ],
    "statements": [
        f"SELECT * FROM (DESCRIBE {ITEMS})",
    ],
}


# Status of (Origin, Impact, Column). Unlisted constructions are exact in all three.
EXACT = "exact"
GAP = "not_covered"
OUTSIDE = "outside_cell_lineage"
AMBIGUOUS = "ambiguous"
ALL_EXACT = (EXACT, EXACT, EXACT)

DISTINCT_ROWS = {
    "statements-00": (OUTSIDE, OUTSIDE, OUTSIDE),
}

DUPLICATE_ROWS = {
    **DISTINCT_ROWS,
    "windows-10": (AMBIGUOUS, EXACT, EXACT),
    "windows-13": (AMBIGUOUS, EXACT, EXACT),
    "aggregates-06": (AMBIGUOUS, EXACT, EXACT),
}
