-- PH: allow the read-only public Origin role to resolve application tables.
-- Existing table grants remain read-only; no customer data is changed.
GRANT USAGE ON SCHEMA picho TO picho_origin;
GRANT SELECT ON TABLE
    picho.picho_domains,
    picho.picho_sites,
    picho.picho_site_releases
TO picho_origin;
