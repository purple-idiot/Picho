-- PH-08: read-only database identity for the public static origin.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'picho_origin') THEN
        CREATE ROLE picho_origin LOGIN;
    END IF;
END
$$;
ALTER ROLE picho_origin WITH LOGIN PASSWORD :'origin_password';
GRANT CONNECT ON DATABASE picho TO picho_origin;
GRANT USAGE ON SCHEMA public TO picho_origin;
GRANT SELECT ON picho_domains, picho_sites, picho_site_releases TO picho_origin;
