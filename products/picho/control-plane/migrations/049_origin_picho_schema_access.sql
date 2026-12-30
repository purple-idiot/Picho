-- PH: allow the read-only public Origin role to resolve application tables.
-- Existing table grants remain read-only; no customer data is changed.
-- The deployed database uses the picho schema, while clean installs historically
-- create these tables in public. Resolve the schema from the actual table catalog.
DO $$
DECLARE
    origin_schema TEXT;
BEGIN
    SELECT n.nspname
      INTO origin_schema
      FROM pg_class AS domains
      JOIN pg_namespace AS n ON n.oid = domains.relnamespace
     WHERE domains.relname = 'picho_domains'
       AND domains.relkind IN ('r', 'p')
       AND EXISTS (
           SELECT 1 FROM pg_class AS sites
            WHERE sites.relnamespace = n.oid
              AND sites.relname = 'picho_sites'
              AND sites.relkind IN ('r', 'p')
       )
       AND EXISTS (
           SELECT 1 FROM pg_class AS releases
            WHERE releases.relnamespace = n.oid
              AND releases.relname = 'picho_site_releases'
              AND releases.relkind IN ('r', 'p')
       )
     ORDER BY CASE n.nspname WHEN 'picho' THEN 0 WHEN 'public' THEN 1 ELSE 2 END
     LIMIT 1;

    IF origin_schema IS NULL THEN
        RAISE EXCEPTION 'Picho Origin tables were not found in a common schema';
    END IF;

    EXECUTE format('GRANT USAGE ON SCHEMA %I TO picho_origin', origin_schema);
    EXECUTE format(
        'GRANT SELECT ON TABLE %I.picho_domains, %I.picho_sites, %I.picho_site_releases TO picho_origin',
        origin_schema, origin_schema, origin_schema
    );
END
$$;
