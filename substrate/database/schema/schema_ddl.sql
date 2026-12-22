DO $flock_roles$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'flock_app') THEN
        CREATE ROLE flock_app NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'flock_pack_installer') THEN
        CREATE ROLE flock_pack_installer NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
    END IF;
END $flock_roles$;

--
-- PostgreSQL database dump
--


-- Dumped from database version 16.16 (Debian 16.16-1.pgdg12+1)
-- Dumped by pg_dump version 16.16 (Debian 16.16-1.pgdg12+1)

SET statement_timeout = 0;
SET lock_timeout = 0;
SET idle_in_transaction_session_timeout = 0;
SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;
SELECT pg_catalog.set_config('search_path', '', false);
SET check_function_bodies = false;
SET xmloption = content;
SET client_min_messages = warning;
SET row_security = off;

--
-- Name: public; Type: SCHEMA; Schema: -; Owner: -
--

-- *not* creating schema, since initdb creates it


--
-- Name: SCHEMA public; Type: COMMENT; Schema: -; Owner: -
--

COMMENT ON SCHEMA public IS '';


--
-- Name: uuid-ossp; Type: EXTENSION; Schema: -; Owner: -
--

CREATE EXTENSION IF NOT EXISTS "uuid-ossp" WITH SCHEMA public;


--
-- Name: EXTENSION "uuid-ossp"; Type: COMMENT; Schema: -; Owner: -
--

COMMENT ON EXTENSION "uuid-ossp" IS 'generate universally unique identifiers (UUIDs)';


--
-- Name: vector; Type: EXTENSION; Schema: -; Owner: -
--

CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public;


--
-- Name: EXTENSION vector; Type: COMMENT; Schema: -; Owner: -
--

COMMENT ON EXTENSION vector IS 'vector data type and ivfflat and hnsw access methods';


--
-- Name: fn_bootstrap_principal_rooms(text, text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_bootstrap_principal_rooms(p_principal_id text, p_role_id text DEFAULT ''::text) RETURNS integer
    LANGUAGE plpgsql
    AS $$
DECLARE
    v_pid text := btrim(COALESCE(p_principal_id, ''));
    v_eff_role text := lower(btrim(COALESCE(p_role_id, '')));
    v_user_role text;
    v_def_room text := '';
    v_inserted int := 0;
    v_now double precision := EXTRACT(EPOCH FROM clock_timestamp());
BEGIN
    IF v_pid = '' OR lower(v_pid) = 'guest' OR v_eff_role = 'guest' THEN
        RETURN 0;
    END IF;

    SELECT lower(btrim(COALESCE(NULLIF(u.data->>'role', ''), v_eff_role, 'member')))
    INTO v_user_role
    FROM public.catalog_nodes u
    WHERE u.kind = 'user'
      AND u.node_id = v_pid
      AND (u.enabled IS NOT FALSE)
    LIMIT 1;

    IF NOT FOUND OR COALESCE(v_user_role, '') = 'guest' THEN
        RETURN 0;
    END IF;

    IF v_eff_role = '' THEN
        v_eff_role := v_user_role;
    END IF;

    PERFORM pg_advisory_xact_lock(hashtext('room_bootstrap:' || v_pid));

    IF EXISTS (SELECT 1 FROM public.room_membership_bootstrap b WHERE b.principal_id = v_pid) THEN
        RETURN 0;
    END IF;

    SELECT btrim(COALESCE(public.fn_resolve_setting('room.default_room')->>'value', ''))
    INTO v_def_room;

    WITH candidates AS (
        SELECT r.node_id AS room_id
        FROM public.catalog_nodes r
        WHERE r.kind = 'room'
          AND (r.enabled IS NOT FALSE)
          AND COALESCE(r.data->>'type', '') <> 'sanctuary'
          AND NOT (COALESCE(r.data->'metadata'->'banned', '[]'::jsonb) @> to_jsonb(v_pid))
          AND NOT EXISTS (
              SELECT 1
              FROM public.catalog_nodes rm
              WHERE rm.node_id = ('room_mod:' || r.node_id)
                AND COALESCE(rm.data->'banned', '[]'::jsonb) @> to_jsonb(v_pid)
          )
          AND (
              r.data->>'type' = 'public'
              OR r.owner_principal_id = v_pid
              OR COALESCE(r.data->'invited', '[]'::jsonb) @> to_jsonb(v_pid)
              OR COALESCE(r.data->'metadata'->'invited', '[]'::jsonb) @> to_jsonb(v_pid)
              OR jsonb_exists(COALESCE(r.data->'metadata'->'room_roles', '{}'::jsonb), v_pid)
              OR EXISTS (
                  SELECT 1 FROM public.room_favorites rf
                  WHERE rf.principal_id = v_pid AND rf.room_id = r.node_id
              )
              OR EXISTS (
                  SELECT 1 FROM public.messages m
                  WHERE m.room_id = r.node_id AND m.author_principal_id = v_pid
              )
              OR (
                  v_def_room <> ''
                  AND lower(v_def_room) <> 'sanctuary'
                  AND (r.node_id = v_def_room OR r.class_path = v_def_room)
                  AND (
                      r.data->>'type' = 'public'
                      OR v_eff_role = 'admin'
                      OR r.owner_principal_id = v_pid
                      OR COALESCE(r.data->'invited', '[]'::jsonb) @> to_jsonb(v_pid)
                      OR COALESCE(r.data->'metadata'->'invited', '[]'::jsonb) @> to_jsonb(v_pid)
                      OR jsonb_exists(COALESCE(r.data->'metadata'->'room_roles', '{}'::jsonb), v_pid)
                  )
              )
          )
    ),
    ins AS (
        INSERT INTO public.room_memberships (principal_id, room_id, joined_at)
        SELECT v_pid, c.room_id, v_now
        FROM candidates c
        ON CONFLICT (principal_id, room_id) DO NOTHING
        RETURNING room_id
    )
    SELECT COUNT(*)::int INTO v_inserted FROM ins;

    INSERT INTO public.room_membership_bootstrap (principal_id, bootstrapped_at)
    VALUES (v_pid, v_now)
    ON CONFLICT (principal_id) DO NOTHING;

    RETURN v_inserted;
END;
$$;


--
-- Name: fn_catalog_nodes_before(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_catalog_nodes_before() RETURNS trigger
    LANGUAGE plpgsql
    AS $_$
DECLARE
    v_old_cmp jsonb;
    v_new_cmp jsonb;
    v_parts text[];
    v_old_parts text[];
    v_accum text;
    v_parent text;
    v_i int;
    v_steps_up int;
    v_old_idx int;
    v_root text;
    v_root_dom text;
BEGIN
    IF TG_OP IN ('INSERT', 'UPDATE') THEN
        IF NEW.kind = 'workflow' THEN
            IF NEW.class_path IS NULL OR NEW.class_path !~ '^[a-z0-9_]+(\.[a-z0-9_-]+)+$' THEN
                RAISE EXCEPTION '[1004] Invalid workflow class_path: %', NEW.class_path;
            END IF;
            IF NEW.class_path = 'identity.user' OR NEW.class_path LIKE 'identity.user.%' THEN
                NEW.tier := 'composite';
                NEW.data := jsonb_set(COALESCE(NEW.data, '{}'::jsonb), '{tier}', '"composite"'::jsonb, true) - 'cron_expression' - 'event_channel';
                NEW.allowed_surfaces := ARRAY(
                    SELECT s FROM unnest(COALESCE(NEW.allowed_surfaces, ARRAY[]::text[])) AS s
                    WHERE lower(s) NOT IN ('cron', 'boot', 'bus', 'event')
                );
            END IF;
        ELSIF NEW.class_path IS NULL OR NEW.class_path !~ '^[a-z0-9_]+(\.[a-z0-9_-]+)*$' THEN
            RAISE EXCEPTION '[1004] Invalid catalog class_path: %', NEW.class_path;
        END IF;
    END IF;

    IF TG_OP = 'INSERT' OR (TG_OP = 'UPDATE' AND (OLD.class_path IS DISTINCT FROM NEW.class_path OR OLD.parent_class_path IS DISTINCT FROM NEW.parent_class_path)) THEN
        IF NEW.kind = 'instance' THEN
            NEW.parent_class_path := NULL;
        ELSE
            SELECT class_path INTO v_root FROM public.catalog_nodes WHERE kind = 'instance' LIMIT 1;
            IF v_root IS NULL THEN
                RAISE EXCEPTION 'catalog_nodes instance root (kind = instance) is missing; cannot place node %', NEW.class_path;
            END IF;

            IF NEW.kind = 'workflow' THEN
                v_root_dom := split_part(NEW.class_path, '.', 1);
                IF position('.' in NEW.class_path) = 0 OR NOT EXISTS (
                    SELECT 1 FROM public.catalog_nodes
                    WHERE class_path = v_root_dom
                      AND kind = 'domain'
                      AND parent_class_path = v_root
                      AND enabled = true
                ) THEN
                    RAISE EXCEPTION 'Root domain "%" does not exist in catalog_nodes (kind = domain). Workflows cannot auto-create top-level domains.', v_root_dom;
                END IF;
            END IF;

            IF position('.' in NEW.class_path) = 0 THEN
                NEW.parent_class_path := COALESCE(NULLIF(NEW.parent_class_path, ''), v_root);
                NEW.domain := NEW.class_path;
            ELSE
                IF NEW.parent_class_path IS NULL OR NEW.parent_class_path = '' OR (TG_OP = 'UPDATE' AND OLD.class_path IS DISTINCT FROM NEW.class_path AND NEW.parent_class_path IS NOT DISTINCT FROM OLD.parent_class_path) THEN
                    NEW.parent_class_path := regexp_replace(NEW.class_path, '\.[^.]+$', '');
                END IF;
                IF NEW.kind = 'domain' OR COALESCE(NEW.domain, '') = '' THEN
                    NEW.domain := split_part(NEW.class_path, '.', 1);
                END IF;
            END IF;

            IF NEW.parent_class_path IS NOT NULL
               AND NEW.parent_class_path != v_root
               AND NOT EXISTS (SELECT 1 FROM public.catalog_nodes WHERE class_path = NEW.parent_class_path)
            THEN
                v_parts := string_to_array(NEW.parent_class_path, '.');
                IF TG_OP = 'UPDATE' THEN
                    v_old_parts := string_to_array(OLD.class_path, '.');
                END IF;
                v_accum := '';
                v_parent := v_root;
                FOR v_i IN 1..array_length(v_parts, 1) LOOP
                    IF v_i = 1 THEN
                        v_accum := v_parts[1];
                    ELSE
                        v_parent := v_accum;
                        v_accum := v_accum || '.' || v_parts[v_i];
                    END IF;

                    IF v_i = 1 AND (NEW.kind IN ('workflow', 'worker') OR v_parts[1] IN ('substrate', 'surface', 'portal', 'worker', 'edge', 'context', 'macro')) THEN
                        v_parent := v_accum;
                        CONTINUE;
                    END IF;

                    v_steps_up := array_length(v_parts, 1) - v_i + 1;
                    v_old_idx := CASE WHEN TG_OP = 'UPDATE' THEN array_length(v_old_parts, 1) - v_steps_up ELSE 0 END;

                    IF NOT (TG_OP = 'UPDATE' AND v_old_idx >= 1 AND v_parts[v_i] = v_old_parts[v_old_idx]) THEN
                        INSERT INTO public.catalog_nodes (
                            class_path, parent_class_path, node_id, kind, domain, tier, title, description,
                            owner_principal_id, version_num, enabled, is_locked, allowed_surfaces,
                            input_schema, output_schema, data, created_at, updated_at
                        ) VALUES (
                            v_accum,
                            v_parent,
                            CASE WHEN v_i = 1 THEN 'dom_' || v_accum ELSE 'cls_' || replace(v_accum, '.', '_') END,
                            CASE WHEN v_i = 1 THEN 'domain' ELSE 'class' END,
                            v_parts[1],
                            'system',
                            initcap(replace(v_parts[v_i], '_', ' ')),
                            CASE WHEN v_i = 1 THEN 'Top-level domain ' || v_accum ELSE 'Hierarchical class node ' || v_accum END,
                            'principal_operator',
                            1,
                            true,
                            true,
                            '{}'::text[],
                            '{}'::jsonb,
                            '{}'::jsonb,
                            jsonb_build_object('auto_created', true, 'segment', v_parts[v_i]),
                            EXTRACT(EPOCH FROM clock_timestamp()),
                            EXTRACT(EPOCH FROM clock_timestamp())
                        ) ON CONFLICT (class_path) DO NOTHING;
                    END IF;
                END LOOP;
            END IF;
        END IF;
    END IF;

    IF TG_OP IN ('INSERT', 'UPDATE') AND NEW.kind != 'workflow' THEN
        NEW.allowed_surfaces := '{}'::text[];
    END IF;

    IF TG_OP = 'INSERT' THEN
        IF NEW.version_num IS NULL OR NEW.version_num < 1 THEN
            NEW.version_num := 1;
        END IF;
        IF NEW.created_at IS NULL OR NEW.created_at = 0 THEN
            NEW.created_at := EXTRACT(EPOCH FROM clock_timestamp());
        END IF;
        IF NEW.updated_at IS NULL OR NEW.updated_at = 0 THEN
            NEW.updated_at := EXTRACT(EPOCH FROM clock_timestamp());
        END IF;
        RETURN NEW;
    ELSIF TG_OP = 'UPDATE' THEN
        INSERT INTO public.catalog_revisions (class_path, kind, version_num, title, snapshot_json, created_at)
        VALUES (
            OLD.class_path,
            OLD.kind,
            OLD.version_num,
            OLD.title,
            to_jsonb(OLD) || CASE
                WHEN OLD.kind = 'workflow' THEN jsonb_build_object(
                    'workflow_id', OLD.node_id,
                    'name', OLD.title,
                    'steps_json', OLD.data->'steps',
                    'category', OLD.data->>'category',
                    'tag', OLD.data->>'tag',
                    'event_channel', OLD.data->>'event_channel',
                    'cron_expression', OLD.data->>'cron_expression',
                    'ai_invokable', OLD.data->'ai_invokable',
                    'default_role', OLD.data->>'default_role',
                    'render_mode', OLD.data->>'render_mode'
                )
                ELSE '{}'::jsonb
            END,
            OLD.updated_at
        )
        ON CONFLICT (class_path, version_num) DO NOTHING;

        v_old_cmp := to_jsonb(OLD) - 'version_num' - 'is_locked' - 'enabled' - 'updated_at';
        v_new_cmp := to_jsonb(NEW) - 'version_num' - 'is_locked' - 'enabled' - 'updated_at';
        IF v_old_cmp IS DISTINCT FROM v_new_cmp THEN
            NEW.version_num := GREATEST(
                COALESCE((SELECT MAX(version_num) FROM public.catalog_revisions WHERE class_path = NEW.class_path), 0),
                OLD.version_num
            ) + 1;
            NEW.updated_at := EXTRACT(EPOCH FROM clock_timestamp());
        END IF;
        RETURN NEW;
    ELSIF TG_OP = 'DELETE' THEN
        INSERT INTO public.catalog_revisions (class_path, kind, version_num, title, snapshot_json, created_at)
        VALUES (
            OLD.class_path,
            OLD.kind,
            OLD.version_num,
            OLD.title,
            to_jsonb(OLD) || CASE
                WHEN OLD.kind = 'workflow' THEN jsonb_build_object(
                    'workflow_id', OLD.node_id,
                    'name', OLD.title,
                    'steps_json', OLD.data->'steps',
                    'category', OLD.data->>'category',
                    'tag', OLD.data->>'tag',
                    'event_channel', OLD.data->>'event_channel',
                    'cron_expression', OLD.data->>'cron_expression',
                    'ai_invokable', OLD.data->'ai_invokable',
                    'default_role', OLD.data->>'default_role',
                    'render_mode', OLD.data->>'render_mode'
                )
                ELSE '{}'::jsonb
            END,
            EXTRACT(EPOCH FROM clock_timestamp())
        )
        ON CONFLICT (class_path, version_num) DO NOTHING;
        DELETE FROM public.catalog_edges WHERE target_class_path = OLD.class_path;
        RETURN OLD;
    END IF;
    RETURN NEW;
END;
$_$;


--
-- Name: fn_catalog_setting_contract(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_catalog_setting_contract() RETURNS trigger
    LANGUAGE plpgsql
    AS $_$
DECLARE
    v_err text;
BEGIN
    IF NEW.kind <> 'setting' THEN
        RETURN NEW;
    END IF;
    IF NEW.class_path = 'system.default.setting' AND NEW.enabled = false THEN
        RETURN NEW;
    END IF;
    IF NEW.class_path ~ '(^|\.)settings(\.|$)' THEN
        RAISE EXCEPTION '[1004] Setting class_path must not use a .settings kind-grouping segment or reserved system.settings.* path (got %).', NEW.class_path;
    END IF;
    IF NEW.class_path LIKE 'identity.user.%' THEN
        IF NEW.class_path !~ '^identity\.user\.[A-Za-z0-9_-]+\.[a-z0-9][a-z0-9_]*$' THEN
            RAISE EXCEPTION '[1004] Personal setting class_path must match identity.user.<pid>.<key> (got %).', NEW.class_path;
        END IF;
    ELSE
        IF NEW.class_path !~ '^[a-z0-9][a-z0-9_-]*(\.[a-z0-9][a-z0-9_-]*)*\.[a-z0-9][a-z0-9_]*$'
           OR NEW.class_path = 'identity.user'
           OR (split_part(NEW.class_path, '.', 1) = 'system' AND split_part(NEW.class_path, '.', 2) = 'default') THEN
            RAISE EXCEPTION '[1004] Domain setting class_path must match <domain>.<key> or <domain>.<sub_class>.<key> (got %).', NEW.class_path;
        END IF;
    END IF;
    v_err := public.fn_setting_value_error(NEW.data);
    IF v_err <> '' THEN
        RAISE EXCEPTION '% (%)', v_err, NEW.class_path;
    END IF;
    RETURN NEW;
END;
$_$;


--
-- Name: fn_cron_field_matches(text, integer, integer, integer, boolean); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_cron_field_matches(p_field text, p_val integer, p_lo integer, p_hi integer, p_is_dow boolean DEFAULT false) RETURNS boolean
    LANGUAGE plpgsql IMMUTABLE
    AS $_$
DECLARE
    v_target int := CASE WHEN p_is_dow THEN ((p_val % 7) + 7) % 7 ELSE p_val END;
    v_max_raw int := CASE WHEN p_is_dow THEN 7 ELSE p_hi END;
    v_item text;
    v_slash text[];
    v_base text;
    v_step int;
    v_dash text[];
    v_start int;
    v_end int;
    v_n int;
BEGIN
    IF p_field IS NULL OR btrim(p_field) = '' THEN
        RETURN false;
    END IF;

    FOREACH v_item IN ARRAY string_to_array(btrim(p_field), ',') LOOP
        IF v_item IS NULL OR v_item = '' THEN
            CONTINUE;
        END IF;
        v_slash := string_to_array(v_item, '/');
        IF array_length(v_slash, 1) > 2 OR array_length(v_slash, 1) < 1 THEN
            CONTINUE;
        END IF;
        v_base := v_slash[1];
        v_step := 1;
        IF array_length(v_slash, 1) = 2 THEN
            IF v_slash[2] !~ '^[0-9]{1,4}$' THEN
                CONTINUE;
            END IF;
            v_step := v_slash[2]::int;
            IF v_step < 1 THEN
                CONTINUE;
            END IF;
        END IF;

        IF v_base = '*' THEN
            v_start := p_lo;
            v_end := v_max_raw;
        ELSIF position('-' IN v_base) > 0 THEN
            v_dash := string_to_array(v_base, '-');
            IF array_length(v_dash, 1) IS DISTINCT FROM 2 THEN
                CONTINUE;
            END IF;
            IF v_dash[1] !~ '^[0-9]{1,4}$' OR v_dash[2] !~ '^[0-9]{1,4}$' THEN
                CONTINUE;
            END IF;
            v_start := v_dash[1]::int;
            v_end := v_dash[2]::int;
        ELSE
            IF v_base !~ '^[0-9]{1,4}$' THEN
                CONTINUE;
            END IF;
            v_start := v_base::int;
            v_end := CASE WHEN array_length(v_slash, 1) = 2 THEN v_max_raw ELSE v_start END;
        END IF;

        IF v_start < p_lo OR v_end > v_max_raw OR v_start > v_end THEN
            CONTINUE;
        END IF;

        v_n := v_start;
        WHILE v_n <= v_end LOOP
            IF p_is_dow THEN
                IF (v_n % 7) = v_target THEN
                    RETURN true;
                END IF;
            ELSE
                IF v_n = v_target THEN
                    RETURN true;
                END IF;
            END IF;
            v_n := v_n + v_step;
        END LOOP;
    END LOOP;

    RETURN false;
END;
$_$;


--
-- Name: fn_cron_min_interval_minutes(text, text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_cron_min_interval_minutes(p_expr text, p_tz text) RETURNS integer
    LANGUAGE plpgsql STABLE
    AS $$
DECLARE
    v_anchor timestamptz := date_trunc('minute', clock_timestamp()) - interval '1 minute';
    v_first timestamptz;
    v_prev timestamptz;
    v_next timestamptz;
    v_diff int;
    v_min_diff int := NULL;
    v_iter int;
BEGIN
    v_first := public.fn_next_cron_run_at(p_expr, p_tz, v_anchor);
    IF v_first IS NULL THEN
        RETURN NULL;
    END IF;
    v_prev := v_first;

    FOR v_iter IN 1..32 LOOP
        v_next := public.fn_next_cron_run_at(p_expr, p_tz, v_prev);
        IF v_next IS NULL THEN
            EXIT;
        END IF;
        v_diff := ROUND(EXTRACT(EPOCH FROM (v_next - v_prev)) / 60.0)::int;
        IF v_min_diff IS NULL OR v_diff < v_min_diff THEN
            v_min_diff := v_diff;
        END IF;
        IF v_min_diff <= 1 THEN
            RETURN v_min_diff;
        END IF;
        IF v_iter >= 2 AND (v_next - v_first) > interval '35 days' THEN
            EXIT;
        END IF;
        v_prev := v_next;
    END LOOP;

    RETURN v_min_diff;
END;
$$;


--
-- Name: fn_delete_room_cascade(text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_delete_room_cascade(p_room_id text) RETURNS jsonb
    LANGUAGE plpgsql
    AS $$
DECLARE
    v_rid text := btrim(COALESCE(p_room_id, ''));
    v_room_cp text;
    v_room_title text;
    v_child_cps text[];
    v_cp_del text;
BEGIN
    SELECT class_path, title
    INTO v_room_cp, v_room_title
    FROM public.catalog_nodes
    WHERE kind = 'room' AND node_id = v_rid
    LIMIT 1;

    IF v_room_cp IS NULL THEN
        RETURN jsonb_build_object('deleted', false, 'room_id', v_rid);
    END IF;

    DELETE FROM public.messages WHERE room_id = v_rid;
    DELETE FROM public.room_memberships WHERE room_id = v_rid;
    DELETE FROM public.room_favorites WHERE room_id = v_rid;
    DELETE FROM public.chat_sync_messages WHERE room_id = v_rid;
    DELETE FROM public.scheduled_tasks WHERE room_id = v_rid;
    DELETE FROM public.artifacts WHERE owner_type = 'room' AND owner_id = v_rid;

    WITH RECURSIVE aux_seeds AS (
        SELECT class_path, 0 AS depth
        FROM public.catalog_nodes
        WHERE node_id = ('room_mod:' || v_rid)
           OR class_path = ('room.moderation_state.' || v_rid)
           OR class_path = ('room.skill_chip.' || v_rid)
           OR (kind = 'entity' AND data->>'scope' = ('room:' || v_rid) AND data->>'entity_type' = 'room_skill')
           OR (
               kind = 'context_anchor'
               AND (
                   data->>'scope_id' = v_rid
                   OR data->>'room_id' = v_rid
                   OR data->>'scope' = ('context:' || v_rid)
                   OR parent_class_path = ('context.' || v_rid)
                   OR parent_class_path = ('cognition.context.' || v_rid)
                   OR parent_class_path = v_room_cp
               )
           )
           OR parent_class_path = v_room_cp
           OR parent_class_path = ('room.skill_chip.' || v_rid)
        UNION ALL
        SELECT c.class_path, a.depth + 1
        FROM public.catalog_nodes c
        JOIN aux_seeds a ON c.parent_class_path = a.class_path
        WHERE a.depth < 16
    )
    SELECT ARRAY(
        SELECT class_path
        FROM (
            SELECT class_path, MAX(depth) AS max_d
            FROM aux_seeds
            GROUP BY class_path
        ) s
        ORDER BY max_d DESC, array_length(string_to_array(class_path, '.'), 1) DESC, class_path DESC
    ) INTO v_child_cps;

    IF v_child_cps IS NOT NULL THEN
        FOREACH v_cp_del IN ARRAY v_child_cps LOOP
            DELETE FROM public.catalog_edges
            WHERE source_class_path = v_cp_del OR target_class_path = v_cp_del;
            DELETE FROM public.catalog_nodes WHERE class_path = v_cp_del;
        END LOOP;
    END IF;

    DELETE FROM public.catalog_edges
    WHERE source_class_path = v_room_cp OR target_class_path = v_room_cp;

    DELETE FROM public.catalog_nodes WHERE class_path = v_room_cp;

    RETURN jsonb_build_object(
        'deleted', true,
        'room_id', v_rid,
        'class_path', v_room_cp,
        'room_name', COALESCE(v_room_title, v_rid)
    );
END;
$$;


--
-- Name: fn_format_table_json(jsonb, jsonb); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_format_table_json(headers jsonb, rows jsonb) RETURNS text
    LANGUAGE plpgsql IMMUTABLE
    AS $$
DECLARE
    v_headers text[];
    v_col_count int;
    v_row_count int;
    v_out_rows text[] := ARRAY[]::text[];
    v_row jsonb;
    v_pairs text[];
    v_i int;
    v_j int;
    v_h text;
    v_cell_jb jsonb;
    v_cell_txt text;
BEGIN
    IF headers IS NULL OR jsonb_typeof(headers) != 'array' OR jsonb_array_length(headers) = 0 THEN
        RAISE EXCEPTION 'headers must be a non-empty JSON array';
    END IF;
    IF rows IS NULL OR jsonb_typeof(rows) != 'array' THEN
        RAISE EXCEPTION 'rows must be a JSON array';
    END IF;

    SELECT array_agg(h ORDER BY ord)
    INTO v_headers
    FROM jsonb_array_elements_text(headers) WITH ORDINALITY AS t(h, ord);

    v_col_count := COALESCE(array_length(v_headers, 1), 0);
    v_row_count := jsonb_array_length(rows);

    -- Preserve exact column headers for 0-row tables via JSON matrix header format
    IF v_row_count = 0 THEN
        RETURN '[' || to_json(v_headers)::text || ']';
    END IF;

    FOR v_i IN 0..(v_row_count - 1) LOOP
        v_row := rows->v_i;
        v_pairs := ARRAY[]::text[];
        FOR v_j IN 1..v_col_count LOOP
            v_h := v_headers[v_j];
            IF jsonb_typeof(v_row) = 'array' THEN
                v_cell_jb := CASE WHEN (v_j - 1) < jsonb_array_length(v_row) THEN v_row->(v_j - 1) ELSE NULL END;
                IF v_cell_jb IS NULL OR jsonb_typeof(v_cell_jb) = 'null' THEN
                    v_cell_txt := '';
                ELSIF jsonb_typeof(v_cell_jb) = 'string' THEN
                    v_cell_txt := v_row->>(v_j - 1);
                ELSE
                    v_cell_txt := v_cell_jb::text;
                END IF;
            ELSIF jsonb_typeof(v_row) = 'object' THEN
                v_cell_jb := v_row->v_h;
                IF v_cell_jb IS NULL OR jsonb_typeof(v_cell_jb) = 'null' THEN
                    v_cell_txt := '';
                ELSIF jsonb_typeof(v_cell_jb) = 'string' THEN
                    v_cell_txt := v_row->>v_h;
                ELSE
                    v_cell_txt := v_cell_jb::text;
                END IF;
            ELSE
                RAISE EXCEPTION 'Each row must be a JSON object or array';
            END IF;
            v_pairs := array_append(v_pairs, to_json(v_h)::text || ': ' || to_json(v_cell_txt)::text);
        END LOOP;
        v_out_rows := array_append(v_out_rows, '  {' || array_to_string(v_pairs, ', ') || '}');
    END LOOP;

    RETURN E'[\n' || array_to_string(v_out_rows, E',\n') || E'\n]';
END;
$$;


--
-- Name: fn_is_installed_pack_node(text, text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_is_installed_pack_node(p_class_path text, p_domain text) RETURNS boolean
    LANGUAGE sql STABLE
    AS $$
SELECT EXISTS (
    SELECT 1
    FROM public.pack_installs pi
    WHERE jsonb_exists(COALESCE(pi.node_list, '[]'::jsonb), p_class_path)
) OR EXISTS (
    SELECT 1
    FROM public.catalog_nodes dom
    WHERE dom.kind = 'domain'
      AND dom.domain = p_domain
      AND (
          dom.pack_seal IS NOT NULL
          OR EXISTS (
              SELECT 1
              FROM public.pack_installs pi
              WHERE jsonb_exists(COALESCE(pi.node_list, '[]'::jsonb), dom.class_path)
          )
      )
);
$$;


--
-- Name: fn_is_managed_catalog_node(text, text, text, text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_is_managed_catalog_node(p_class_path text, p_kind text, p_tier text, p_parent_class_path text) RETURNS boolean
    LANGUAGE sql STABLE
    AS $$
SELECT
    p_class_path IS NOT NULL
    AND btrim(p_class_path) <> ''
    AND p_kind = ANY (ARRAY[
        'domain', 'class', 'substrate', 'surface', 'portal', 'worker',
        'endpoint', 'entity', 'artifact', 'ui_module', 'skill', 'role',
        'workflow', 'persona', 'report'
    ]::text[])
    AND p_class_path <> 'cognition.skill.core_agent_protocol'
    AND p_class_path NOT LIKE 'identity.user.%'
    AND p_class_path NOT LIKE 'identity.provider.%'
    AND p_class_path <> 'identity.system.instance'
    AND (p_kind <> 'persona' OR p_class_path LIKE 'identity.persona.%')
    AND (p_kind <> 'workflow' OR COALESCE(p_tier, '') <> 'user')
    AND p_class_path NOT LIKE 'room.moderation_state.%'
    AND p_class_path NOT LIKE 'room.skill_chip.%'
    AND p_class_path <> 'node'
    AND p_class_path <> 'node.test_node_dynamic'
    AND p_class_path NOT LIKE 'node.test_%'
    AND p_class_path <> 'system.cluster_main'
    AND p_class_path NOT LIKE 'system.cluster_main.%'
    AND NOT (
        p_parent_class_path IS NOT NULL
        AND EXISTS (
            SELECT 1
            FROM public.catalog_nodes p
            WHERE p.class_path = p_parent_class_path
              AND p.kind IN ('room', 'user')
        )
    );
$$;


--
-- Name: fn_is_managed_engine_node(text, text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_is_managed_engine_node(p_class_path text, p_kind text) RETURNS boolean
    LANGUAGE sql IMMUTABLE
    AS $$
SELECT
    p_kind = 'cognitive_engine'
    AND p_class_path = ANY (ARRAY[
        'cognition.engine.default',
        'cognition.engine.bge_small',
        'system.default.cognitive_engine'
    ]::text[]);
$$;


--
-- Name: fn_is_managed_mode_node(text, text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_is_managed_mode_node(p_class_path text, p_kind text) RETURNS boolean
    LANGUAGE sql IMMUTABLE
    AS $$
SELECT
    p_class_path IS NOT NULL
    AND btrim(p_class_path) <> ''
    AND p_kind = 'mode'
    AND p_class_path NOT LIKE 'identity.user.%';
$$;


--
-- Name: fn_is_managed_profile_node(text, text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_is_managed_profile_node(p_class_path text, p_kind text) RETURNS boolean
    LANGUAGE sql IMMUTABLE
    AS $$
SELECT
    p_kind = 'cognitive_profile'
    AND p_class_path = ANY (ARRAY[
        'cognition.profile.default',
        'cognition.profile.bge_small',
        'system.default.cognitive_profile'
    ]::text[]);
$$;


--
-- Name: fn_is_managed_setting_node(text, text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_is_managed_setting_node(p_class_path text, p_kind text) RETURNS boolean
    LANGUAGE sql IMMUTABLE
    AS $$
SELECT
    p_class_path IS NOT NULL
    AND btrim(p_class_path) <> ''
    AND p_kind = 'setting'
    AND p_class_path NOT LIKE 'identity.user.%';
$$;


--
-- Name: fn_is_managed_workpool_node(text, text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_is_managed_workpool_node(p_class_path text, p_kind text) RETURNS boolean
    LANGUAGE sql IMMUTABLE
    AS $$
SELECT
    p_class_path = 'cognition.workpool.default'
    AND p_kind = 'workpool';
$$;


--
-- Name: fn_is_sealed_node(text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_is_sealed_node(p_class_path text) RETURNS boolean
    LANGUAGE plpgsql STABLE
    AS $$
BEGIN
  RETURN EXISTS (
    SELECT 1
    FROM public.catalog_nodes
    WHERE class_path = p_class_path
      AND pack_seal IS NOT NULL
  );
END;
$$;


--
-- Name: fn_is_seed_auth_provider_node(text, text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_is_seed_auth_provider_node(p_class_path text, p_kind text) RETURNS boolean
    LANGUAGE sql IMMUTABLE
    AS $$
SELECT
    p_kind = 'entity'
    AND p_class_path = 'identity.provider.oidc_default';
$$;


--
-- Name: fn_is_seed_only_skill_node(text, text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_is_seed_only_skill_node(p_class_path text, p_kind text) RETURNS boolean
    LANGUAGE sql IMMUTABLE
    AS $$
SELECT
    p_kind = 'skill'
    AND p_class_path = 'cognition.skill.core_agent_protocol';
$$;


--
-- Name: fn_is_valid_cron_expr(text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_is_valid_cron_expr(p_expr text) RETURNS boolean
    LANGUAGE plpgsql IMMUTABLE
    AS $_$
DECLARE
    v_clean text;
    v_parts text[];
    v_idx int;
    v_lo int;
    v_hi int;
    v_field text;
    v_item text;
    v_slash text[];
    v_base text;
    v_step int;
    v_dash text[];
    v_a int;
    v_b int;
BEGIN
    IF p_expr IS NULL THEN
        RETURN false;
    END IF;
    v_clean := btrim(p_expr);
    IF v_clean = '' THEN
        RETURN false;
    END IF;
    v_parts := regexp_split_to_array(v_clean, '[[:space:]]+');
    IF array_length(v_parts, 1) IS DISTINCT FROM 5 THEN
        RETURN false;
    END IF;

    FOR v_idx IN 1..5 LOOP
        v_field := v_parts[v_idx];
        IF v_field IS NULL OR v_field = '' THEN
            RETURN false;
        END IF;
        CASE v_idx
            WHEN 1 THEN v_lo := 0; v_hi := 59;
            WHEN 2 THEN v_lo := 0; v_hi := 23;
            WHEN 3 THEN v_lo := 1; v_hi := 31;
            WHEN 4 THEN v_lo := 1; v_hi := 12;
            WHEN 5 THEN v_lo := 0; v_hi := 7;
        END CASE;

        FOREACH v_item IN ARRAY string_to_array(v_field, ',') LOOP
            IF v_item IS NULL OR v_item = '' THEN
                RETURN false;
            END IF;
            v_slash := string_to_array(v_item, '/');
            IF array_length(v_slash, 1) IS NULL OR array_length(v_slash, 1) > 2 OR array_length(v_slash, 1) < 1 THEN
                RETURN false;
            END IF;
            v_base := v_slash[1];
            IF v_base IS NULL OR v_base = '' THEN
                RETURN false;
            END IF;
            IF array_length(v_slash, 1) = 2 THEN
                IF v_slash[2] IS NULL OR v_slash[2] !~ '^[0-9]{1,4}$' THEN
                    RETURN false;
                END IF;
                v_step := v_slash[2]::int;
                IF v_step < 1 THEN
                    RETURN false;
                END IF;
            END IF;

            IF v_base = '*' THEN
                CONTINUE;
            ELSIF position('-' in v_base) > 0 THEN
                v_dash := string_to_array(v_base, '-');
                IF array_length(v_dash, 1) IS DISTINCT FROM 2 THEN
                    RETURN false;
                END IF;
                IF v_dash[1] !~ '^[0-9]{1,4}$' OR v_dash[2] !~ '^[0-9]{1,4}$' THEN
                    RETURN false;
                END IF;
                v_a := v_dash[1]::int;
                v_b := v_dash[2]::int;
                IF v_a < v_lo OR v_b > v_hi OR v_a > v_b THEN
                    RETURN false;
                END IF;
            ELSE
                IF v_base !~ '^[0-9]{1,4}$' THEN
                    RETURN false;
                END IF;
                v_a := v_base::int;
                IF v_a < v_lo OR v_a > v_hi THEN
                    RETURN false;
                END IF;
            END IF;
        END LOOP;
    END LOOP;

    RETURN true;
END;
$_$;


--
-- Name: fn_migrate_modes_v2(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_migrate_modes_v2() RETURNS jsonb
    LANGUAGE plpgsql
    AS $$
DECLARE
    v_migrated_already boolean;
    v_glide_seeded boolean;
    v_sleep_sched jsonb;
    v_after_migrated int := 0;
    v_glide_inserted int := 0;
    v_deleted_legacy int := 0;
    v_rec record;
    v_ov_key text;
    v_ov_val jsonb;
    v_err text;
    v_cur_mode text;
    v_remapped_override text := '';
    v_wf_cp text;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM public.catalog_nodes WHERE class_path = 'system.mode.cruise' AND kind = 'mode' AND enabled = true)
       OR NOT EXISTS (SELECT 1 FROM public.catalog_nodes WHERE class_path = 'system.mode.glide' AND kind = 'mode' AND enabled = true)
       OR NOT EXISTS (SELECT 1 FROM public.catalog_nodes WHERE class_path = 'system.mode.afterburner' AND kind = 'mode' AND enabled = true) THEN
        RAISE EXCEPTION '[1004] Holistic starter modes system.mode.{cruise,glide,afterburner} must exist before fn_migrate_modes_v2().';
    END IF;

    -- Guardrail 1: Always normalize system.default.mode template in place
    UPDATE public.catalog_nodes
    SET title = 'Default Mode Template',
        description = 'Starter template for creating custom holistic operating modes.',
        enabled = false,
        data = jsonb_build_object(
            'icon', '🎛️',
            'label', 'Custom Mode',
            'description', 'Holistic operating mode with sparse relational overrides across domains, crons, workpools, personas, and engines.',
            'is_baseline', false,
            'auto_schedule', NULL::jsonb
        ),
        updated_at = EXTRACT(EPOCH FROM clock_timestamp())
    WHERE class_path = 'system.default.mode'
      AND kind = 'mode';

    SELECT EXISTS (SELECT 1 FROM public.mode_migration_state WHERE migration_key = 'modes_v2_migrated') INTO v_migrated_already;
    SELECT EXISTS (SELECT 1 FROM public.mode_migration_state WHERE migration_key = 'modes_v2_glide_seeded') INTO v_glide_seeded;

    IF NOT v_migrated_already THEN
        -- Preserve system.mode.sleep auto_schedule onto system.mode.afterburner if present
        SELECT data->'auto_schedule' INTO v_sleep_sched
        FROM public.catalog_nodes
        WHERE class_path = 'system.mode.sleep' AND kind = 'mode'
        LIMIT 1;
        IF v_sleep_sched IS NOT NULL AND jsonb_typeof(v_sleep_sched) = 'object' THEN
            UPDATE public.catalog_nodes
            SET data = jsonb_set(data, '{auto_schedule}', v_sleep_sched, true),
                updated_at = EXTRACT(EPOCH FROM clock_timestamp())
            WHERE class_path = 'system.mode.afterburner' AND kind = 'mode';
        END IF;

        -- Migrate legacy <domain>.mode.sleep settings & schedules into mode_overrides under system.mode.afterburner
        FOR v_rec IN
            SELECT class_path, data
            FROM public.catalog_nodes
            WHERE kind = 'mode'
              AND (class_path = 'system.mode.sleep' OR class_path LIKE '%.mode.sleep')
        LOOP
            IF jsonb_typeof(v_rec.data->'settings') = 'object' THEN
                FOR v_ov_key, v_ov_val IN SELECT key, value FROM jsonb_each(v_rec.data->'settings') LOOP
                    v_err := public.fn_validate_mode_override(v_ov_key, 'value', v_ov_val);
                    IF v_err = '' THEN
                        INSERT INTO public.mode_overrides (mode_class_path, target_class_path, target_kind, field_name, override_value, updated_by)
                        VALUES ('system.mode.afterburner', btrim(v_ov_key), 'setting', 'value', v_ov_val, 'system:migrate_v2')
                        ON CONFLICT (mode_class_path, target_class_path, field_name) DO NOTHING;
                        IF FOUND THEN v_after_migrated := v_after_migrated + 1; END IF;
                    END IF;
                END LOOP;
            END IF;

            IF jsonb_typeof(v_rec.data->'schedules') = 'object' THEN
                FOR v_ov_key, v_ov_val IN SELECT key, value FROM jsonb_each(v_rec.data->'schedules') LOOP
                    v_err := public.fn_validate_mode_override(v_ov_key, 'cron_expression', v_ov_val);
                    IF v_err = '' THEN
                        INSERT INTO public.mode_overrides (mode_class_path, target_class_path, target_kind, field_name, override_value, updated_by)
                        VALUES ('system.mode.afterburner', btrim(v_ov_key), 'workflow', 'cron_expression', v_ov_val, 'system:migrate_v2')
                        ON CONFLICT (mode_class_path, target_class_path, field_name) DO NOTHING;
                        IF FOUND THEN v_after_migrated := v_after_migrated + 1; END IF;
                    END IF;
                END LOOP;
            END IF;
        END LOOP;

        INSERT INTO public.mode_migration_state (migration_key, details)
        VALUES ('modes_v2_migrated', jsonb_build_object('afterburner_overrides_migrated', v_after_migrated))
        ON CONFLICT (migration_key) DO NOTHING;
    END IF;

    -- One-time starter overrides for Glide (pause GPU-heavy background crons; zero engine unloads by default)
    IF NOT v_glide_seeded THEN
        FOREACH v_wf_cp IN ARRAY ARRAY[
            'legislation.pipeline.sync',
            'legislation.pipeline.sync_federal_register',
            'legislation.pipeline.analyze_backlog',
            'legislation.pipeline.sync_indicators',
            'news.pipeline.sync',
            'tracker.triage.drain'
        ] LOOP
            IF public.fn_validate_mode_override(v_wf_cp, 'cron_expression', '"paused"'::jsonb) = '' THEN
                INSERT INTO public.mode_overrides (mode_class_path, target_class_path, target_kind, field_name, override_value, updated_by)
                VALUES ('system.mode.glide', v_wf_cp, 'workflow', 'cron_expression', '"paused"'::jsonb, 'system:migrate_v2')
                ON CONFLICT (mode_class_path, target_class_path, field_name) DO NOTHING;
                IF FOUND THEN v_glide_inserted := v_glide_inserted + 1; END IF;
            END IF;
        END LOOP;

        INSERT INTO public.mode_migration_state (migration_key, details)
        VALUES ('modes_v2_glide_seeded', jsonb_build_object('glide_paused_crons', v_glide_inserted))
        ON CONFLICT (migration_key) DO NOTHING;
    END IF;

    -- Remap system.mode_override slug ('default' -> 'cruise', 'sleep' -> 'afterburner')
    SELECT lower(btrim(COALESCE(data->'value'->>'mode', ''))) INTO v_cur_mode
    FROM public.catalog_nodes
    WHERE class_path = 'system.mode_override' AND kind = 'setting'
    LIMIT 1;
    IF v_cur_mode IN ('default', 'sleep') THEN
        v_remapped_override := CASE WHEN v_cur_mode = 'default' THEN 'cruise' ELSE 'afterburner' END;
        UPDATE public.catalog_nodes
        SET data = jsonb_set(data, '{value,mode}', to_jsonb(v_remapped_override), true),
            updated_at = EXTRACT(EPOCH FROM clock_timestamp())
        WHERE class_path = 'system.mode_override' AND kind = 'setting';
    END IF;

    -- Remove obsolete legacy mode edges/nodes (preserving system.default.mode)
    DELETE FROM public.catalog_edges
    WHERE source_class_path IN ('system.mode.default', 'system.mode.sleep')
       OR target_class_path IN ('system.mode.default', 'system.mode.sleep')
       OR source_class_path LIKE '%.mode.sleep'
       OR target_class_path LIKE '%.mode.sleep'
       OR source_class_path LIKE '%.mode.default'
       OR target_class_path LIKE '%.mode.default';

    DELETE FROM public.catalog_nodes
    WHERE kind = 'mode'
      AND class_path <> 'system.default.mode'
      AND (
          class_path IN ('system.mode.default', 'system.mode.sleep')
          OR class_path LIKE '%.mode.sleep'
          OR class_path LIKE '%.mode.default'
      );
    GET DIAGNOSTICS v_deleted_legacy = ROW_COUNT;

    RETURN jsonb_build_object(
        'status', 'ok',
        'afterburner_overrides_migrated', v_after_migrated,
        'glide_paused_crons', v_glide_inserted,
        'remapped_override', v_remapped_override,
        'deleted_legacy_nodes', v_deleted_legacy
    );
END;
$$;


--
-- Name: fn_migrate_profiles_to_engines(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_migrate_profiles_to_engines() RETURNS jsonb
    LANGUAGE plpgsql
    AS $$
DECLARE
    v_grp record;
    v_prof record;
    v_eng_id text;
    v_eng_cp text;
    v_suffix int;
    v_eng_data jsonb;
    v_prof_data jsonb;
    v_sp jsonb;
    v_reason text;
    v_backend text;
    v_is_cloud boolean;
    v_created int := 0;
    v_migrated int := 0;
    v_created_ids jsonb := '[]'::jsonb;
    v_migrated_ids jsonb := '[]'::jsonb;
    v_eng_keys text[] := ARRAY[
        'backend', 'model_name', 'device_id', 'port', 'max_model_len', 'image',
        'kv_cache_dtype', 'quantization', 'gpu_memory_utilization',
        'enable_prefix_caching', 'enforce_eager', 'is_boot_preset', 'boot_preset',
        'engine_args', 'extra_args', 'api_base_url', 'endpoint_class_path',
        'allowed_hosts', 'secret_env_key', 'extra_headers', 'net_profile',
        'container_name', 'env', 'endpoint', 'url', 'roles'
    ];
BEGIN
    CREATE TEMP TABLE IF NOT EXISTS _tmp_prof_mig (
        class_path text PRIMARY KEY,
        node_id text NOT NULL,
        title text NOT NULL,
        enabled boolean NOT NULL,
        data jsonb NOT NULL,
        is_boot boolean NOT NULL,
        is_cloud boolean NOT NULL,
        spec_key text NOT NULL,
        engine_payload jsonb NOT NULL
    ) ON COMMIT DROP;
    TRUNCATE TABLE _tmp_prof_mig;

    INSERT INTO _tmp_prof_mig (
        class_path, node_id, title, enabled, data, is_boot, is_cloud, spec_key, engine_payload
    )
    SELECT
        p.class_path,
        p.node_id,
        p.title,
        p.enabled,
        p.data,
        COALESCE((p.data->>'is_boot_preset')::boolean, (p.data->>'boot_preset')::boolean, false) AS is_boot,
        (lower(btrim(COALESCE(p.data->>'backend', ''))) IN ('openai_api', 'anthropic_api', 'gemini_api')) AS is_cloud,
        CASE
            WHEN lower(btrim(COALESCE(p.data->>'backend', ''))) IN ('openai_api', 'anthropic_api', 'gemini_api') THEN
                jsonb_build_object(
                    'backend', lower(btrim(COALESCE(p.data->>'backend', ''))),
                    'model_name', btrim(COALESCE(p.data->>'model_name', '')),
                    'max_model_len', CASE WHEN COALESCE(btrim(p.data->>'max_model_len'), '') <> '' AND pg_input_is_valid(btrim(p.data->>'max_model_len'), 'integer') THEN (btrim(p.data->>'max_model_len'))::int ELSE NULL END,
                    'api_base_url', btrim(COALESCE(p.data->>'api_base_url', '')),
                    'endpoint_class_path', btrim(COALESCE(p.data->>'endpoint_class_path', '')),
                    'allowed_hosts', COALESCE(p.data->'allowed_hosts', '[]'::jsonb),
                    'secret_env_key', btrim(COALESCE(p.data->>'secret_env_key', '')),
                    'extra_headers', COALESCE(p.data->'extra_headers', '{}'::jsonb)
                )::text
            ELSE
                jsonb_build_object(
                    'backend', lower(btrim(COALESCE(p.data->>'backend', ''))),
                    'model_name', btrim(COALESCE(p.data->>'model_name', '')),
                    'device_id', lower(btrim(COALESCE(p.data->>'device_id', ''))),
                    'port', CASE WHEN COALESCE(btrim(p.data->>'port'), '') <> '' AND pg_input_is_valid(btrim(p.data->>'port'), 'integer') THEN (btrim(p.data->>'port'))::int ELSE NULL END,
                    'max_model_len', CASE WHEN COALESCE(btrim(p.data->>'max_model_len'), '') <> '' AND pg_input_is_valid(btrim(p.data->>'max_model_len'), 'integer') THEN (btrim(p.data->>'max_model_len'))::int ELSE NULL END,
                    'image', btrim(COALESCE(p.data->>'image', '')),
                    'kv_cache_dtype', btrim(COALESCE(p.data->>'kv_cache_dtype', '')),
                    'quantization', btrim(COALESCE(p.data->>'quantization', '')),
                    'gpu_memory_utilization', CASE WHEN COALESCE(btrim(p.data->>'gpu_memory_utilization'), '') <> '' AND pg_input_is_valid(btrim(p.data->>'gpu_memory_utilization'), 'double precision') THEN (btrim(p.data->>'gpu_memory_utilization'))::double precision ELSE 0.0 END,
                    'enable_prefix_caching', COALESCE((p.data->>'enable_prefix_caching')::boolean, false),
                    'enforce_eager', COALESCE((p.data->>'enforce_eager')::boolean, false),
                    'engine_args', COALESCE(p.data->'engine_args', '{}'::jsonb),
                    'extra_args', COALESCE(p.data->'extra_args', '[]'::jsonb)
                )::text
        END AS spec_key,
        CASE
            WHEN lower(btrim(COALESCE(p.data->>'backend', ''))) IN ('openai_api', 'anthropic_api', 'gemini_api') THEN
                jsonb_build_object(
                    'backend', lower(btrim(COALESCE(p.data->>'backend', ''))),
                    'model_name', btrim(COALESCE(p.data->>'model_name', '')),
                    'max_model_len', CASE WHEN COALESCE(btrim(p.data->>'max_model_len'), '') <> '' AND pg_input_is_valid(btrim(p.data->>'max_model_len'), 'integer') THEN (btrim(p.data->>'max_model_len'))::int ELSE NULL END,
                    'device_id', 'cloud',
                    'port', NULL::int,
                    'image', '',
                    'api_base_url', btrim(COALESCE(p.data->>'api_base_url', '')),
                    'endpoint_class_path', btrim(COALESCE(p.data->>'endpoint_class_path', '')),
                    'allowed_hosts', COALESCE(p.data->'allowed_hosts', '[]'::jsonb),
                    'secret_env_key', btrim(COALESCE(p.data->>'secret_env_key', '')),
                    'extra_headers', COALESCE(p.data->'extra_headers', '{}'::jsonb)
                )
            ELSE
                jsonb_build_object(
                    'backend', lower(btrim(COALESCE(p.data->>'backend', ''))),
                    'model_name', btrim(COALESCE(p.data->>'model_name', '')),
                    'device_id', lower(btrim(COALESCE(p.data->>'device_id', ''))),
                    'port', CASE WHEN COALESCE(btrim(p.data->>'port'), '') <> '' AND pg_input_is_valid(btrim(p.data->>'port'), 'integer') THEN (btrim(p.data->>'port'))::int ELSE NULL END,
                    'max_model_len', CASE WHEN COALESCE(btrim(p.data->>'max_model_len'), '') <> '' AND pg_input_is_valid(btrim(p.data->>'max_model_len'), 'integer') THEN (btrim(p.data->>'max_model_len'))::int ELSE NULL END,
                    'image', btrim(COALESCE(p.data->>'image', '')),
                    'kv_cache_dtype', btrim(COALESCE(p.data->>'kv_cache_dtype', '')),
                    'quantization', btrim(COALESCE(p.data->>'quantization', '')),
                    'gpu_memory_utilization', CASE WHEN COALESCE(btrim(p.data->>'gpu_memory_utilization'), '') <> '' AND pg_input_is_valid(btrim(p.data->>'gpu_memory_utilization'), 'double precision') THEN (btrim(p.data->>'gpu_memory_utilization'))::double precision ELSE 0.0 END,
                    'enable_prefix_caching', COALESCE((p.data->>'enable_prefix_caching')::boolean, false),
                    'enforce_eager', COALESCE((p.data->>'enforce_eager')::boolean, false),
                    'engine_args', COALESCE(p.data->'engine_args', '{}'::jsonb),
                    'extra_args', COALESCE(p.data->'extra_args', '[]'::jsonb)
                )
                || CASE WHEN jsonb_exists(p.data, 'net_profile') THEN jsonb_build_object('net_profile', p.data->'net_profile') ELSE '{}'::jsonb END
                || CASE WHEN jsonb_exists(p.data, 'container_name') THEN jsonb_build_object('container_name', p.data->'container_name') ELSE '{}'::jsonb END
                || CASE WHEN jsonb_exists(p.data, 'env') THEN jsonb_build_object('env', p.data->'env') ELSE '{}'::jsonb END
                || CASE WHEN jsonb_exists(p.data, 'endpoint') THEN jsonb_build_object('endpoint', p.data->'endpoint') ELSE '{}'::jsonb END
                || CASE WHEN jsonb_exists(p.data, 'url') THEN jsonb_build_object('url', p.data->'url') ELSE '{}'::jsonb END
        END AS engine_payload
    FROM public.catalog_nodes p
    WHERE p.kind = 'cognitive_profile'
      AND p.class_path <> 'system.default.cognitive_profile'
      AND (
          COALESCE(btrim(p.data->>'engine_id'), '') = ''
          OR NOT EXISTS (
              SELECT 1 FROM public.catalog_nodes e
              WHERE e.kind = 'cognitive_engine'
                AND e.class_path <> 'system.default.cognitive_engine'
                AND (
                    e.data->>'engine_id' = p.data->>'engine_id'
                    OR e.node_id = p.data->>'engine_id'
                    OR e.class_path = p.data->>'engine_id'
                    OR e.class_path = 'cognition.engine.' || COALESCE(p.data->>'engine_id', '')
                )
          )
      );

    FOR v_grp IN
        SELECT
            spec_key,
            BOOL_OR(is_boot) AS eng_is_boot,
            BOOL_OR(enabled) AS eng_enabled,
            (ARRAY_AGG(node_id ORDER BY (node_id = 'default') DESC, is_boot DESC, node_id ASC))[1] AS preferred_id,
            (ARRAY_AGG(title ORDER BY (node_id = 'default') DESC, is_boot DESC, node_id ASC))[1] AS preferred_title,
            (ARRAY_AGG(engine_payload ORDER BY (node_id = 'default') DESC, is_boot DESC, node_id ASC))[1] AS payload
        FROM _tmp_prof_mig
        GROUP BY spec_key
        ORDER BY preferred_id ASC
    LOOP
        -- Reuse any pre-existing engine with identical backend+model_name+device_id+port+max_model_len+engine_args
        SELECT COALESCE(NULLIF(btrim(e.data->>'engine_id'), ''), regexp_replace(e.node_id, '^engine_', '')) INTO v_eng_id
        FROM public.catalog_nodes e
        WHERE e.kind = 'cognitive_engine'
          AND e.class_path <> 'system.default.cognitive_engine'
          AND lower(btrim(COALESCE(e.data->>'backend', ''))) = lower(btrim(COALESCE(v_grp.payload->>'backend', '')))
          AND btrim(COALESCE(e.data->>'model_name', '')) = btrim(COALESCE(v_grp.payload->>'model_name', ''))
          AND COALESCE(e.data->>'max_model_len', '') = COALESCE(v_grp.payload->>'max_model_len', '')
          AND lower(btrim(COALESCE(e.data->>'device_id', ''))) = lower(btrim(COALESCE(v_grp.payload->>'device_id', '')))
          AND COALESCE(e.data->>'port', '') = COALESCE(v_grp.payload->>'port', '')
          AND COALESCE(e.data->'engine_args', '{}'::jsonb) = COALESCE(v_grp.payload->'engine_args', '{}'::jsonb)
          AND COALESCE(e.data->>'api_base_url', '') = COALESCE(v_grp.payload->>'api_base_url', '')
        LIMIT 1;

        IF v_eng_id IS NULL THEN
            v_eng_id := v_grp.preferred_id;
            v_suffix := 2;
            WHILE EXISTS (
                SELECT 1 FROM public.catalog_nodes e
                WHERE e.class_path = 'cognition.engine.' || v_eng_id OR e.node_id = 'engine_' || v_eng_id
            ) LOOP
                v_eng_id := v_grp.preferred_id || '_eng' || v_suffix::text;
                v_suffix := v_suffix + 1;
            END LOOP;

            v_eng_cp := 'cognition.engine.' || v_eng_id;
            v_eng_data := v_grp.payload || jsonb_build_object(
                'engine_id', v_eng_id,
                'name', v_grp.preferred_title,
                'is_boot_preset', v_grp.eng_is_boot
            );

            INSERT INTO public.catalog_nodes (
                class_path, parent_class_path, node_id, kind, domain, tier,
                title, description, owner_principal_id, version_num, enabled,
                is_locked, allowed_surfaces, input_schema, output_schema, data,
                created_at, updated_at
            ) VALUES (
                v_eng_cp,
                'cognition.engine',
                'engine_' || v_eng_id,
                'cognitive_engine',
                'cognition',
                'system',
                v_grp.preferred_title,
                'Inference engine ' || v_grp.preferred_title || ' (' || COALESCE(v_grp.payload->>'backend', '') || ': ' || COALESCE(v_grp.payload->>'model_name', '') || ')',
                'principal_operator',
                1,
                v_grp.eng_enabled,
                false,
                ARRAY['uds', 'http', 'edge']::text[],
                '{}'::jsonb,
                '{}'::jsonb,
                v_eng_data,
                EXTRACT(EPOCH FROM clock_timestamp()),
                EXTRACT(EPOCH FROM clock_timestamp())
            )
            ON CONFLICT (class_path) DO NOTHING;

            IF FOUND THEN
                v_created := v_created + 1;
                v_created_ids := v_created_ids || jsonb_build_array(v_eng_id);
            END IF;
        END IF;

        FOR v_prof IN
            SELECT * FROM _tmp_prof_mig WHERE spec_key = v_grp.spec_key
        LOOP
            v_sp := COALESCE(v_prof.data->'sampling_params', '{}'::jsonb);
            IF NOT jsonb_exists(v_sp, 'temperature') AND jsonb_exists(v_prof.data, 'temperature') THEN
                v_sp := v_sp || jsonb_build_object('temperature', v_prof.data->'temperature');
            END IF;
            IF NOT jsonb_exists(v_sp, 'top_p') AND jsonb_exists(v_prof.data, 'top_p') THEN
                v_sp := v_sp || jsonb_build_object('top_p', v_prof.data->'top_p');
            END IF;
            IF NOT jsonb_exists(v_sp, 'max_tokens') AND jsonb_exists(v_prof.data, 'max_tokens') THEN
                v_sp := v_sp || jsonb_build_object('max_tokens', v_prof.data->'max_tokens');
            END IF;
            v_reason := COALESCE(NULLIF(btrim(v_sp->>'reasoning_effort'), ''), NULLIF(btrim(v_prof.data->>'reasoning_effort'), ''), '');
            IF v_reason <> '' THEN
                v_sp := v_sp || jsonb_build_object('reasoning_effort', v_reason);
            END IF;

            -- Strip engine-only keys and retain slim per-call profile data + engine_id
            v_prof_data := (v_prof.data - v_eng_keys) || jsonb_build_object(
                'profile_id', v_prof.node_id,
                'name', v_prof.title,
                'engine_id', v_eng_id,
                'task', COALESCE(NULLIF(btrim(v_prof.data->>'task'), ''), 'text_to_text'),
                'is_default', COALESCE((v_prof.data->>'is_default')::boolean, false),
                'sampling_params', v_sp
            );
            IF NOT jsonb_exists(v_prof_data, 'timeout_sec') THEN
                v_prof_data := v_prof_data || jsonb_build_object('timeout_sec', 180);
            END IF;

            UPDATE public.catalog_nodes
            SET data = v_prof_data,
                updated_at = EXTRACT(EPOCH FROM clock_timestamp())
            WHERE class_path = v_prof.class_path;

            v_migrated := v_migrated + 1;
            v_migrated_ids := v_migrated_ids || jsonb_build_array(v_prof.node_id);
        END LOOP;
    END LOOP;

    -- Also ensure any already-linked profile with stray engine keys has engine keys stripped
    FOR v_prof IN
        SELECT p.class_path, p.node_id, p.title, p.data
        FROM public.catalog_nodes p
        WHERE p.kind = 'cognitive_profile'
          AND p.class_path <> 'system.default.cognitive_profile'
          AND COALESCE(btrim(p.data->>'engine_id'), '') <> ''
          AND EXISTS (SELECT 1 FROM unnest(v_eng_keys) k WHERE jsonb_exists(p.data, k))
    LOOP
        v_prof_data := (v_prof.data - v_eng_keys) || jsonb_build_object(
            'profile_id', v_prof.node_id,
            'name', v_prof.title
        );
        UPDATE public.catalog_nodes
        SET data = v_prof_data,
            updated_at = EXTRACT(EPOCH FROM clock_timestamp())
        WHERE class_path = v_prof.class_path;
        v_migrated := v_migrated + 1;
        v_migrated_ids := v_migrated_ids || jsonb_build_array(v_prof.node_id);
    END LOOP;

    RETURN jsonb_build_object(
        'created_engines', v_created,
        'migrated_profiles', v_migrated,
        'engine_ids', v_created_ids,
        'profile_ids', v_migrated_ids
    );
END;
$$;


--
-- Name: fn_migrate_relocate_7dtd_skill(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_migrate_relocate_7dtd_skill() RETURNS jsonb
    LANGUAGE plpgsql
    AS $$
DECLARE
    v_already boolean;
    v_gs_exists boolean;
    v_old public.catalog_nodes%ROWTYPE;
    v_moved boolean := false;
    v_edges_repointed int := 0;
    v_deleted_old int := 0;
BEGIN
    SELECT EXISTS (
        SELECT 1 FROM public.mode_migration_state WHERE migration_key = 'relocate_7dtd_skill_v1'
    ) INTO v_already;
    IF v_already THEN
        RETURN jsonb_build_object('status', 'already_applied');
    END IF;

    SELECT EXISTS (
        SELECT 1 FROM public.catalog_nodes WHERE class_path = 'gameserver' AND kind = 'domain'
    ) INTO v_gs_exists;
    IF NOT v_gs_exists THEN
        RETURN jsonb_build_object('status', 'skipped', 'reason', 'gameserver_not_installed');
    END IF;

    SELECT * INTO v_old
    FROM public.catalog_nodes
    WHERE class_path = 'cognition.skill.skill_gameserver_7dtd_ul';

    IF FOUND THEN
        IF NOT EXISTS (SELECT 1 FROM public.catalog_nodes WHERE class_path = 'gameserver.7dtd_ul') THEN
            -- Temporarily free node_id uniqueness if needed by inserting after repointing via DELETE+INSERT in same tx
            INSERT INTO public.catalog_nodes (
                class_path, parent_class_path, node_id, kind, domain, tier,
                title, description, owner_principal_id, version_num, enabled, is_locked,
                allowed_surfaces, input_schema, output_schema, data, created_at, updated_at
            ) VALUES (
                'gameserver.7dtd_ul', 'gameserver', 'skill_gameserver_7dtd_ul_new', 'skill', 'gameserver', v_old.tier,
                v_old.title, v_old.description, v_old.owner_principal_id, v_old.version_num, v_old.enabled, v_old.is_locked,
                v_old.allowed_surfaces, v_old.input_schema, v_old.output_schema, v_old.data,
                v_old.created_at, EXTRACT(EPOCH FROM clock_timestamp())
            );
            v_moved := true;
        END IF;

        INSERT INTO public.catalog_edges (source_class_path, rel_type, target_class_path, metadata)
        SELECT ce.source_class_path, ce.rel_type, 'gameserver.7dtd_ul', ce.metadata
        FROM public.catalog_edges ce
        WHERE ce.target_class_path = 'cognition.skill.skill_gameserver_7dtd_ul'
          AND ce.source_class_path <> 'cognition.skill'
        ON CONFLICT (source_class_path, rel_type, target_class_path) DO NOTHING;
        GET DIAGNOSTICS v_edges_repointed = ROW_COUNT;

        DELETE FROM public.catalog_edges
        WHERE source_class_path = 'cognition.skill.skill_gameserver_7dtd_ul'
           OR target_class_path = 'cognition.skill.skill_gameserver_7dtd_ul';

        DELETE FROM public.catalog_nodes
        WHERE class_path = 'cognition.skill.skill_gameserver_7dtd_ul';
        GET DIAGNOSTICS v_deleted_old = ROW_COUNT;

        UPDATE public.catalog_nodes
        SET node_id = 'skill_gameserver_7dtd_ul',
            updated_at = EXTRACT(EPOCH FROM clock_timestamp())
        WHERE class_path = 'gameserver.7dtd_ul'
          AND node_id = 'skill_gameserver_7dtd_ul_new';
    END IF;

    INSERT INTO public.mode_migration_state (migration_key, applied_at, details)
    VALUES (
        'relocate_7dtd_skill_v1',
        EXTRACT(EPOCH FROM clock_timestamp()),
        jsonb_build_object(
            'moved', v_moved,
            'edges_repointed', v_edges_repointed,
            'deleted_old', v_deleted_old
        )
    )
    ON CONFLICT (migration_key) DO NOTHING;

    RETURN jsonb_build_object(
        'status', 'applied',
        'moved', v_moved,
        'edges_repointed', v_edges_repointed,
        'deleted_old', v_deleted_old
    );
END;
$$;


--
-- Name: fn_migrate_retire_nostr(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_migrate_retire_nostr() RETURNS jsonb
    LANGUAGE plpgsql
    AS $$
DECLARE
    v_already boolean;
    v_del_edges int := 0;
    v_del_nodes int := 0;
    v_del_setting int := 0;
    v_patched_dispatch boolean := false;
    v_tmp_cnt int := 0;
    v_d1_data jsonb;
    v_steps jsonb;
    v_new_steps jsonb := '[]'::jsonb;
    v_step jsonb;
    v_sid text;
    v_q text;
    v_new_q text;
    v_cfg_start int;
    v_eval_start int;
BEGIN
    SELECT EXISTS (
        SELECT 1 FROM public.mode_migration_state WHERE migration_key = 'retire_nostr_v1'
    ) INTO v_already;
    IF v_already THEN
        RETURN jsonb_build_object('status', 'already_applied');
    END IF;

    DELETE FROM public.catalog_edges
    WHERE source_class_path IN ('nostr', 'substrate.nostr', 'legislation.alert_nostr_enabled')
       OR target_class_path IN ('nostr', 'substrate.nostr', 'legislation.alert_nostr_enabled');
    GET DIAGNOSTICS v_del_edges = ROW_COUNT;

    -- Patch legislation.alerts.dispatch_one if present and still referencing nostr
    SELECT data INTO v_d1_data
    FROM public.catalog_nodes
    WHERE class_path = 'legislation.alerts.dispatch_one'
      AND kind = 'workflow'
    LIMIT 1;

    IF v_d1_data IS NOT NULL AND (
        v_d1_data::text LIKE '%publish_nostr%'
        OR v_d1_data::text LIKE '%legislation.alert_nostr_enabled%'
    ) THEN
        v_steps := COALESCE(v_d1_data->'steps', '[]'::jsonb);
        FOR v_step IN SELECT elem FROM jsonb_array_elements(v_steps) AS elem LOOP
            v_sid := COALESCE(v_step->>'id', '');
            IF v_sid IN ('check_nostr_enabled', 'publish_nostr', 'skip_nostr') THEN
                CONTINUE;
            ELSIF v_sid = 'load_context' THEN
                v_q := COALESCE(v_step->'params'->>'query', '');
                v_new_q := v_q;
                v_cfg_start := strpos(v_new_q, E'cfg AS (\n');
                v_eval_start := strpos(v_new_q, E'eval AS (\n');
                IF v_cfg_start > 0 AND v_eval_start > v_cfg_start THEN
                    v_new_q := left(v_new_q, v_cfg_start - 1) || substring(v_new_q FROM v_eval_start);
                END IF;
                v_new_q := replace(v_new_q, E'\n        (cfg.nostr_raw IS NOT NULL) AS cfg_ok,', '');
                v_new_q := replace(v_new_q, E'\n             AND cfg.nostr_raw IS NOT NULL', '');
                v_new_q := replace(v_new_q, E',\n        (COALESCE(cfg.nostr_raw, ''false'') = ''true'') AS alert_nostr_enabled', '');
                v_new_q := replace(v_new_q, E'\n    CROSS JOIN cfg', '');
                v_new_q := replace(v_new_q, ' OR NOT e.cfg_ok', '');
                v_new_q := replace(v_new_q, 'WHEN NOT e.cfg_ok OR e.alert_base_url = ''''', 'WHEN e.alert_base_url = ''''');
                v_new_q := replace(
                    v_new_q,
                    '[1004] Missing, invalid, or unresolvable legislation.portal URL or alert_nostr_enabled (zero-default policy).',
                    '[1004] Missing, invalid, or unresolvable legislation.portal URL (zero-default policy).'
                );
                v_new_q := replace(v_new_q, E'\n    e.alert_nostr_enabled,', '');
                IF v_new_q LIKE '%alert_nostr_enabled%' OR v_new_q LIKE '%cfg.%' OR v_new_q LIKE '%cfg_ok%' THEN
                    RAISE EXCEPTION '[1004] Failed removing alert_nostr_enabled from legislation.alerts.dispatch_one.load_context';
                END IF;
                v_step := jsonb_set(v_step, '{params,query}', to_jsonb(v_new_q), true);
                v_new_steps := v_new_steps || jsonb_build_array(v_step);
            ELSIF v_sid = 'finalize_alert_data' THEN
                v_step := jsonb_set(v_step, '{depends_on}', '["publish_feed_event"]'::jsonb, true);
                v_step := jsonb_set(
                    v_step,
                    '{mapping}',
                    to_jsonb(
                        '{%- set b = steps.build_brief.output -%}{%- set bd = b.base_record_data -%}{%- set ns_d = namespace(m={}) -%}{%- for k, v in bd.items() -%}{%- set _ = ns_d.m.update({k: v}) -%}{%- endfor -%}{%- set _ = ns_d.m.update({''nostr_published'': false}) -%}{{ {''record_data'': ns_d.m, ''tags'': [''alert'', ''source:'' ~ b.source_type, ''fiscal:'' ~ b.fiscal_direction], ''nostr_published'': false, ''nostr_event_id'': ''''} | tojson }}'::text
                    ),
                    true
                );
                v_new_steps := v_new_steps || jsonb_build_array(v_step);
            ELSE
                v_new_steps := v_new_steps || jsonb_build_array(v_step);
            END IF;
        END LOOP;

        v_d1_data := jsonb_set(v_d1_data, '{steps}', v_new_steps, true);
        UPDATE public.catalog_nodes
        SET data = v_d1_data,
            updated_at = EXTRACT(EPOCH FROM clock_timestamp())
        WHERE class_path = 'legislation.alerts.dispatch_one'
          AND kind = 'workflow';
        v_patched_dispatch := true;
    END IF;

    DELETE FROM public.catalog_nodes WHERE class_path = 'legislation.alert_nostr_enabled';
    GET DIAGNOSTICS v_del_setting = ROW_COUNT;

    -- Delete substrate.nostr (child) before nostr (parent domain)
    DELETE FROM public.catalog_nodes WHERE class_path = 'substrate.nostr';
    GET DIAGNOSTICS v_tmp_cnt = ROW_COUNT;
    v_del_nodes := v_del_nodes + v_tmp_cnt;

    DELETE FROM public.catalog_nodes WHERE domain = 'nostr' OR class_path = 'nostr';
    GET DIAGNOSTICS v_tmp_cnt = ROW_COUNT;
    v_del_nodes := v_del_nodes + v_tmp_cnt;

    INSERT INTO public.mode_migration_state (migration_key, applied_at, details)
    VALUES (
        'retire_nostr_v1',
        EXTRACT(EPOCH FROM clock_timestamp()),
        jsonb_build_object(
            'deleted_edges', v_del_edges,
            'deleted_nodes', v_del_nodes,
            'deleted_setting', v_del_setting,
            'patched_dispatch_one', v_patched_dispatch
        )
    )
    ON CONFLICT (migration_key) DO NOTHING;

    RETURN jsonb_build_object(
        'status', 'applied',
        'deleted_edges', v_del_edges,
        'deleted_nodes', v_del_nodes,
        'deleted_setting', v_del_setting,
        'patched_dispatch_one', v_patched_dispatch
    );
END;
$$;


--
-- Name: fn_migrate_room_memberships(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_migrate_room_memberships() RETURNS jsonb
    LANGUAGE plpgsql
    AS $$
DECLARE
    v_rec record;
    v_bootstrapped_cnt int := 0;
    v_inserted_cnt int := 0;
    v_one_cnt int := 0;
BEGIN
    FOR v_rec IN
        SELECT u.node_id, COALESCE(NULLIF(btrim(u.data->>'role'), ''), 'member') AS role_id
        FROM public.catalog_nodes u
        WHERE u.kind = 'user'
          AND (u.enabled IS NOT FALSE)
          AND lower(u.node_id) <> 'guest'
          AND lower(COALESCE(u.data->>'role', 'member')) <> 'guest'
          AND NOT EXISTS (
              SELECT 1 FROM public.room_membership_bootstrap b WHERE b.principal_id = u.node_id
          )
        ORDER BY u.node_id ASC
    LOOP
        v_one_cnt := public.fn_bootstrap_principal_rooms(v_rec.node_id, v_rec.role_id);
        v_bootstrapped_cnt := v_bootstrapped_cnt + 1;
        v_inserted_cnt := v_inserted_cnt + COALESCE(v_one_cnt, 0);
    END LOOP;

    RETURN jsonb_build_object(
        'bootstrapped_principals', v_bootstrapped_cnt,
        'inserted_memberships', v_inserted_cnt
    );
END;
$$;


--
-- Name: fn_migrate_web_search_settings(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_migrate_web_search_settings() RETURNS jsonb
    LANGUAGE plpgsql
    AS $$
DECLARE
    v_already boolean;
    v_lang text;
    v_lang_updated boolean := false;
    v_engs jsonb;
    v_new_engs jsonb;
    v_engs_updated boolean := false;
BEGIN
    SELECT EXISTS (SELECT 1 FROM public.mode_migration_state WHERE migration_key = 'web_search_v1_healed') INTO v_already;
    IF v_already THEN
        RETURN jsonb_build_object('status', 'already_applied');
    END IF;

    SELECT lower(btrim(COALESCE(data->>'value', ''))) INTO v_lang
    FROM public.catalog_nodes
    WHERE class_path = 'web.search_language' AND kind = 'setting'
    LIMIT 1;
    IF v_lang = 'en' THEN
        UPDATE public.catalog_nodes
        SET data = jsonb_set(data, '{value}', '"en-US"'::jsonb, true),
            updated_at = EXTRACT(EPOCH FROM clock_timestamp())
        WHERE class_path = 'web.search_language' AND kind = 'setting';
        v_lang_updated := true;
    END IF;

    SELECT data->'value' INTO v_engs
    FROM public.catalog_nodes
    WHERE class_path = 'web.searxng_engines' AND kind = 'setting'
    LIMIT 1;
    IF v_engs IS NOT NULL AND jsonb_typeof(v_engs) = 'array' AND (v_engs ? 'startpage') THEN
        IF v_engs = '["startpage", "duckduckgo", "wikipedia"]'::jsonb THEN
            v_new_engs := '["duckduckgo", "bing", "mojeek", "wikipedia"]'::jsonb;
        ELSE
            SELECT COALESCE(jsonb_agg(e), '[]'::jsonb) INTO v_new_engs
            FROM (
                SELECT el AS e FROM jsonb_array_elements_text(v_engs) AS el
                WHERE lower(btrim(el)) NOT IN ('', 'startpage')
                UNION
                SELECT x AS e FROM unnest(ARRAY['bing', 'mojeek']) AS x
            ) sub;
        END IF;
        UPDATE public.catalog_nodes
        SET data = jsonb_set(data, '{value}', v_new_engs, true),
            updated_at = EXTRACT(EPOCH FROM clock_timestamp())
        WHERE class_path = 'web.searxng_engines' AND kind = 'setting';
        v_engs_updated := true;
    END IF;

    INSERT INTO public.mode_migration_state (migration_key, details)
    VALUES (
        'web_search_v1_healed',
        jsonb_build_object('lang_updated', v_lang_updated, 'engines_updated', v_engs_updated)
    )
    ON CONFLICT (migration_key) DO NOTHING;

    RETURN jsonb_build_object(
        'status', 'ok',
        'lang_updated', v_lang_updated,
        'engines_updated', v_engs_updated
    );
END;
$$;


--
-- Name: fn_next_cron_run_at(text, text, timestamp with time zone); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_next_cron_run_at(p_expr text, p_tz text, p_after timestamp with time zone DEFAULT clock_timestamp()) RETURNS timestamp with time zone
    LANGUAGE plpgsql STABLE
    AS $$
DECLARE
    v_clean text := btrim(COALESCE(p_expr, ''));
    v_tz text := btrim(COALESCE(p_tz, ''));
    v_parts text[];
    v_dom_wild boolean;
    v_dow_wild boolean;
    v_start_utc timestamptz;
    v_start_local timestamp;
    v_cur_date date;
    v_day_offset int;
    v_year int;
    v_month int;
    v_dom int;
    v_dow int;
    v_dom_match boolean;
    v_dow_match boolean;
    v_hh int;
    v_mm int;
    v_min_hh int;
    v_min_mm int;
    v_cand_utc timestamptz;
    v_cand_local timestamp;
BEGIN
    IF NOT public.fn_is_valid_cron_expr(v_clean) THEN
        RAISE EXCEPTION '[1004] Invalid 5-field cron expression: %', v_clean;
    END IF;
    IF v_tz = '' OR NOT EXISTS (SELECT 1 FROM pg_timezone_names WHERE name = v_tz) THEN
        RAISE EXCEPTION '[1004] Unknown IANA timezone: %', v_tz;
    END IF;

    v_parts := regexp_split_to_array(v_clean, '[[:space:]]+');
    v_dom_wild := (v_parts[3] = '*');
    v_dow_wild := (v_parts[5] = '*');

    v_start_utc := date_trunc('minute', COALESCE(p_after, clock_timestamp())) + interval '1 minute';
    v_start_local := (v_start_utc AT TIME ZONE v_tz);

    -- Span up to ~4.05 years to guarantee finding leap-day schedules (0 0 29 2 *).
    FOR v_day_offset IN 0..1480 LOOP
        v_cur_date := v_start_local::date + v_day_offset;
        v_month := EXTRACT(MONTH FROM v_cur_date)::int;
        IF NOT public.fn_cron_field_matches(v_parts[4], v_month, 1, 12, false) THEN
            CONTINUE;
        END IF;

        v_dom := EXTRACT(DAY FROM v_cur_date)::int;
        v_dow := EXTRACT(DOW FROM v_cur_date)::int;
        v_dom_match := public.fn_cron_field_matches(v_parts[3], v_dom, 1, 31, false);
        v_dow_match := public.fn_cron_field_matches(v_parts[5], v_dow, 0, 6, true);

        IF NOT v_dom_wild AND NOT v_dow_wild THEN
            IF NOT (v_dom_match OR v_dow_match) THEN
                CONTINUE;
            END IF;
        ELSE
            IF NOT (v_dom_match AND v_dow_match) THEN
                CONTINUE;
            END IF;
        END IF;

        v_year := EXTRACT(YEAR FROM v_cur_date)::int;
        v_min_hh := CASE WHEN v_day_offset = 0 THEN EXTRACT(HOUR FROM v_start_local)::int ELSE 0 END;

        FOR v_hh IN v_min_hh..23 LOOP
            IF NOT public.fn_cron_field_matches(v_parts[2], v_hh, 0, 23, false) THEN
                CONTINUE;
            END IF;

            v_min_mm := CASE
                WHEN v_day_offset = 0 AND v_hh = v_min_hh THEN EXTRACT(MINUTE FROM v_start_local)::int
                ELSE 0
            END;

            FOR v_mm IN v_min_mm..59 LOOP
                IF NOT public.fn_cron_field_matches(v_parts[1], v_mm, 0, 59, false) THEN
                    CONTINUE;
                END IF;

                v_cand_utc := make_timestamp(v_year, v_month, v_dom, v_hh, v_mm, 0) AT TIME ZONE v_tz;
                IF v_cand_utc < v_start_utc THEN
                    CONTINUE;
                END IF;
                -- Verify wall clock round-trip to skip non-existent DST spring-forward minutes.
                v_cand_local := v_cand_utc AT TIME ZONE v_tz;
                IF v_cand_local::date = v_cur_date
                   AND EXTRACT(HOUR FROM v_cand_local)::int = v_hh
                   AND EXTRACT(MINUTE FROM v_cand_local)::int = v_mm THEN
                    RETURN v_cand_utc;
                END IF;
            END LOOP;
        END LOOP;
    END LOOP;

    RETURN NULL;
END;
$$;


--
-- Name: fn_package_import_bundle(jsonb, text, boolean); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_package_import_bundle(p_bundle jsonb, p_import_mode text, p_dry_run boolean) RETURNS jsonb
    LANGUAGE plpgsql
    AS $_$
DECLARE
    v_scope_mode text;
    v_domains text[];
    v_inst_root text;
    v_nodes_arr jsonb;
    v_settings_arr jsonb;
    v_modes_arr jsonb;
    v_workpools_arr jsonb;
    v_engines_arr jsonb;
    v_profiles_arr jsonb;
    v_seed_skills_arr jsonb;
    v_auth_providers_arr jsonb;
    v_ui_assets_obj jsonb := NULL;
    v_ui_asset_names jsonb := '[]'::jsonb;
    v_ui_asset_cnt int := 0;
    v_ui_asset_total_bytes bigint := 0;
    v_ui_asset_rec record;
    v_ui_asset_bytes int;
    v_ui_asset_ctype text;
    v_core_14 constant text[] := ARRAY[
        'cognition','database','docs','ekv','http','hypervisor','identity',
        'inference','room','sdlc','system','tracker','web','workflow'
    ]::text[];

    v_to_insert jsonb := '[]'::jsonb;
    v_to_update jsonb := '[]'::jsonb;
    v_to_seed_settings jsonb := '[]'::jsonb;
    v_to_keep_settings jsonb := '[]'::jsonb;
    v_to_update_setting_metadata jsonb := '[]'::jsonb;
    v_setting_metadata_warnings jsonb := '[]'::jsonb;
    v_to_seed_modes jsonb := '[]'::jsonb;
    v_to_keep_modes jsonb := '[]'::jsonb;
    v_to_seed_workpools jsonb := '[]'::jsonb;
    v_to_keep_workpools jsonb := '[]'::jsonb;
    v_to_seed_engines jsonb := '[]'::jsonb;
    v_to_keep_engines jsonb := '[]'::jsonb;
    v_to_seed_profiles jsonb := '[]'::jsonb;
    v_to_keep_profiles jsonb := '[]'::jsonb;
    v_to_seed_skills jsonb := '[]'::jsonb;
    v_to_keep_skills jsonb := '[]'::jsonb;
    v_to_seed_auth_providers jsonb := '[]'::jsonb;
    v_to_keep_auth_providers jsonb := '[]'::jsonb;
    v_to_prune jsonb := '[]'::jsonb;
    v_blocked_prunes jsonb := '[]'::jsonb;

    v_inserted_out jsonb := '[]'::jsonb;
    v_updated_out jsonb := '[]'::jsonb;
    v_seeded_out jsonb := '[]'::jsonb;
    v_kept_out jsonb := '[]'::jsonb;
    v_updated_setting_metadata_out jsonb := '[]'::jsonb;
    v_seeded_modes_out jsonb := '[]'::jsonb;
    v_kept_modes_out jsonb := '[]'::jsonb;
    v_seeded_workpools_out jsonb := '[]'::jsonb;
    v_kept_workpools_out jsonb := '[]'::jsonb;
    v_seeded_engines_out jsonb := '[]'::jsonb;
    v_kept_engines_out jsonb := '[]'::jsonb;
    v_seeded_profiles_out jsonb := '[]'::jsonb;
    v_kept_profiles_out jsonb := '[]'::jsonb;
    v_seeded_skills_out jsonb := '[]'::jsonb;
    v_kept_skills_out jsonb := '[]'::jsonb;
    v_seeded_auth_providers_out jsonb := '[]'::jsonb;
    v_kept_auth_providers_out jsonb := '[]'::jsonb;
    v_pruned_out jsonb := '[]'::jsonb;

    v_node jsonb;
    v_set jsonb;
    v_mode jsonb;
    v_wp jsonb;
    v_eng jsonb;
    v_prof jsonb;
    v_sk jsonb;
    v_ap jsonb;
    v_cp text;
    v_parent text;
    v_nid text;
    v_kind text;
    v_dom text;
    v_tier text;
    v_title text;
    v_desc text;
    v_owner text;
    v_enabled boolean;
    v_is_locked boolean;
    v_surfaces text[];
    v_in_schema jsonb;
    v_out_schema jsonb;
    v_data jsonb;
    v_eff_data jsonb;
    v_eff_enabled boolean;
    v_cand_data jsonb;
    v_meta_err text;
    v_cur public.catalog_nodes%ROWTYPE;
    v_found boolean;
    v_needs_upd boolean;
    v_live_cnt int;
    v_holder_cp text;
    v_rec record;
    v_changed boolean;
    v_child_blockers jsonb;
    v_depth_sort int;
    v_kind_rank int;
BEGIN
    IF p_bundle IS NULL OR jsonb_typeof(p_bundle) <> 'object' THEN
        RAISE EXCEPTION '[1004] Invalid bundle: expected JSON object.';
    END IF;
    IF COALESCE(p_bundle->>'bundle_version', '') <> '2.0' THEN
        RAISE EXCEPTION '[1004] Unsupported or missing bundle_version (expected "2.0", got %).', COALESCE(p_bundle->>'bundle_version', '');
    END IF;

    v_scope_mode := btrim(COALESCE(p_bundle->>'scope_mode', ''));
    IF v_scope_mode NOT IN ('full_system', 'domains') THEN
        RAISE EXCEPTION '[1004] Invalid bundle.scope_mode (expected full_system or domains, got %).', v_scope_mode;
    END IF;

    IF p_bundle->'domains' IS NULL OR jsonb_typeof(p_bundle->'domains') <> 'array' THEN
        RAISE EXCEPTION '[1004] Invalid bundle.domains (expected JSON array).';
    END IF;
    SELECT COALESCE(array_agg(btrim(x)), '{}'::text[])
    INTO v_domains
    FROM jsonb_array_elements_text(p_bundle->'domains') AS t(x)
    WHERE btrim(x) <> '';

    IF v_scope_mode = 'full_system' AND array_length(v_domains, 1) IS NOT NULL THEN
        RAISE EXCEPTION '[1004] bundle.domains must be empty [] when scope_mode = "full_system".';
    END IF;
    IF v_scope_mode = 'domains' AND COALESCE(array_length(v_domains, 1), 0) = 0 THEN
        RAISE EXCEPTION '[1004] bundle.domains must be non-empty when scope_mode = "domains".';
    END IF;

    IF COALESCE(p_import_mode, '') NOT IN ('merge', 'sync_scoped') THEN
        RAISE EXCEPTION '[1004] Invalid import_mode (expected merge or sync_scoped, got %).', COALESCE(p_import_mode, '');
    END IF;
    IF p_dry_run IS NULL THEN
        RAISE EXCEPTION '[1004] Explicit boolean dry_run is required.';
    END IF;

    v_nodes_arr := p_bundle->'nodes';
    v_settings_arr := p_bundle->'settings';
    IF v_nodes_arr IS NULL OR jsonb_typeof(v_nodes_arr) <> 'array' THEN
        RAISE EXCEPTION '[1004] Invalid bundle.nodes (expected JSON array).';
    END IF;
    IF v_settings_arr IS NULL OR jsonb_typeof(v_settings_arr) <> 'array' THEN
        RAISE EXCEPTION '[1004] Invalid bundle.settings (expected JSON array).';
    END IF;
    v_modes_arr := CASE WHEN jsonb_exists(p_bundle, 'modes') THEN p_bundle->'modes' ELSE '[]'::jsonb END;
    IF v_modes_arr IS NULL OR jsonb_typeof(v_modes_arr) <> 'array' THEN
        RAISE EXCEPTION '[1004] Invalid bundle.modes (expected JSON array).';
    END IF;
    v_workpools_arr := CASE WHEN jsonb_exists(p_bundle, 'workpools') THEN p_bundle->'workpools' ELSE '[]'::jsonb END;
    IF v_workpools_arr IS NULL OR jsonb_typeof(v_workpools_arr) <> 'array' THEN
        RAISE EXCEPTION '[1004] Invalid bundle.workpools (expected JSON array).';
    END IF;
    v_engines_arr := CASE WHEN jsonb_exists(p_bundle, 'engines') THEN p_bundle->'engines' ELSE '[]'::jsonb END;
    IF v_engines_arr IS NULL OR jsonb_typeof(v_engines_arr) <> 'array' THEN
        RAISE EXCEPTION '[1004] Invalid bundle.engines (expected JSON array).';
    END IF;
    v_profiles_arr := CASE WHEN jsonb_exists(p_bundle, 'profiles') THEN p_bundle->'profiles' ELSE '[]'::jsonb END;
    IF v_profiles_arr IS NULL OR jsonb_typeof(v_profiles_arr) <> 'array' THEN
        RAISE EXCEPTION '[1004] Invalid bundle.profiles (expected JSON array).';
    END IF;
    v_seed_skills_arr := CASE WHEN jsonb_exists(p_bundle, 'seed_skills') THEN p_bundle->'seed_skills' ELSE '[]'::jsonb END;
    IF v_seed_skills_arr IS NULL OR jsonb_typeof(v_seed_skills_arr) <> 'array' THEN
        RAISE EXCEPTION '[1004] Invalid bundle.seed_skills (expected JSON array).';
    END IF;
    v_auth_providers_arr := CASE WHEN jsonb_exists(p_bundle, 'auth_providers') THEN p_bundle->'auth_providers' ELSE '[]'::jsonb END;
    IF v_auth_providers_arr IS NULL OR jsonb_typeof(v_auth_providers_arr) <> 'array' THEN
        RAISE EXCEPTION '[1004] Invalid bundle.auth_providers (expected JSON array).';
    END IF;
    IF jsonb_exists(p_bundle, 'ui_assets') AND p_bundle->'ui_assets' <> 'null'::jsonb THEN
        IF jsonb_typeof(p_bundle->'ui_assets') <> 'object' THEN
            RAISE EXCEPTION '[1004] Invalid bundle.ui_assets (expected JSON object mapping filename -> UTF-8 string).';
        END IF;
        v_ui_assets_obj := p_bundle->'ui_assets';
        SELECT COUNT(*)::int INTO v_ui_asset_cnt FROM jsonb_object_keys(v_ui_assets_obj);
        IF v_ui_asset_cnt > 25 THEN
            RAISE EXCEPTION '[1004] Pack ui_assets exceeds max file count (% > 25).', v_ui_asset_cnt;
        END IF;
        IF v_ui_asset_cnt > 0 THEN
            IF v_scope_mode <> 'domains' OR COALESCE(array_length(v_domains, 1), 0) <> 1 THEN
                RAISE EXCEPTION '[1004] Unsealed bundle ui_assets requires scope_mode = "domains" with exactly one domain.';
            END IF;
            IF v_domains[1] = ANY(v_core_14) THEN
                RAISE EXCEPTION '[1005] Core-14 domain "%" cannot carry unsealed pack ui_assets.', v_domains[1];
            END IF;
            IF EXISTS (SELECT 1 FROM public.pack_installs WHERE pack_id = v_domains[1]) THEN
                RAISE EXCEPTION '[1005] Pack "%" is sealed in pack_installs; refusing unsealed ui_assets overwrite.', v_domains[1];
            END IF;
            FOR v_ui_asset_rec IN SELECT key AS fn, value AS val FROM jsonb_each(v_ui_assets_obj) ORDER BY key ASC LOOP
                IF v_ui_asset_rec.fn !~ '^[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.(js|css|svg)$' OR position('..' in v_ui_asset_rec.fn) > 0 THEN
                    RAISE EXCEPTION '[1004] Invalid ui_assets filename "%" (expected flat .js/.css/.svg).', v_ui_asset_rec.fn;
                END IF;
                IF jsonb_typeof(v_ui_asset_rec.val) <> 'string' THEN
                    RAISE EXCEPTION '[1004] ui_assets["%"] must be a UTF-8 string.', v_ui_asset_rec.fn;
                END IF;
                v_ui_asset_bytes := octet_length(convert_to(v_ui_asset_rec.val #>> '{}', 'UTF8'));
                IF v_ui_asset_bytes > 524288 THEN
                    RAISE EXCEPTION '[1004] ui_assets["%"] exceeds max file size (% > 524288 bytes).', v_ui_asset_rec.fn, v_ui_asset_bytes;
                END IF;
                v_ui_asset_total_bytes := v_ui_asset_total_bytes + v_ui_asset_bytes;
                IF v_ui_asset_total_bytes > 2097152 THEN
                    RAISE EXCEPTION '[1004] Pack ui_assets exceeds max total size (% > 2097152 bytes).', v_ui_asset_total_bytes;
                END IF;
                v_ui_asset_names := v_ui_asset_names || jsonb_build_array(v_ui_asset_rec.fn);
            END LOOP;
        END IF;
    END IF;

    SELECT class_path INTO v_inst_root
    FROM public.catalog_nodes
    WHERE kind = 'instance'
    LIMIT 1;
    IF v_inst_root IS NULL THEN
        RAISE EXCEPTION '[1004] Target instance root (kind = instance) missing in public.catalog_nodes.';
    END IF;

    CREATE TEMP TABLE IF NOT EXISTS _pkg_v2_incoming_nodes (
        class_path text PRIMARY KEY,
        parent_class_path text,
        node_id text NOT NULL,
        kind text NOT NULL,
        domain text NOT NULL,
        tier text NOT NULL,
        title text NOT NULL,
        description text NOT NULL,
        owner_principal_id text NOT NULL,
        enabled boolean NOT NULL,
        is_locked boolean NOT NULL,
        allowed_surfaces text[] NOT NULL,
        input_schema jsonb NOT NULL,
        output_schema jsonb NOT NULL,
        data jsonb NOT NULL,
        kind_rank int NOT NULL,
        path_depth int NOT NULL
    ) ON COMMIT DROP;
    TRUNCATE TABLE _pkg_v2_incoming_nodes;

    CREATE TEMP TABLE IF NOT EXISTS _pkg_v2_incoming_settings (
        class_path text PRIMARY KEY,
        parent_class_path text,
        node_id text NOT NULL,
        domain text NOT NULL,
        tier text NOT NULL,
        title text NOT NULL,
        description text NOT NULL,
        owner_principal_id text NOT NULL,
        enabled boolean NOT NULL,
        is_locked boolean NOT NULL,
        allowed_surfaces text[] NOT NULL,
        input_schema jsonb NOT NULL,
        output_schema jsonb NOT NULL,
        data jsonb NOT NULL
    ) ON COMMIT DROP;
    TRUNCATE TABLE _pkg_v2_incoming_settings;

    CREATE TEMP TABLE IF NOT EXISTS _pkg_v2_incoming_modes (
        class_path text PRIMARY KEY,
        parent_class_path text,
        node_id text NOT NULL,
        domain text NOT NULL,
        tier text NOT NULL,
        title text NOT NULL,
        description text NOT NULL,
        owner_principal_id text NOT NULL,
        enabled boolean NOT NULL,
        is_locked boolean NOT NULL,
        allowed_surfaces text[] NOT NULL,
        input_schema jsonb NOT NULL,
        output_schema jsonb NOT NULL,
        data jsonb NOT NULL
    ) ON COMMIT DROP;
    TRUNCATE TABLE _pkg_v2_incoming_modes;

    CREATE TEMP TABLE IF NOT EXISTS _pkg_v2_incoming_workpools (
        class_path text PRIMARY KEY,
        parent_class_path text,
        node_id text NOT NULL,
        domain text NOT NULL,
        tier text NOT NULL,
        title text NOT NULL,
        description text NOT NULL,
        owner_principal_id text NOT NULL,
        enabled boolean NOT NULL,
        is_locked boolean NOT NULL,
        allowed_surfaces text[] NOT NULL,
        input_schema jsonb NOT NULL,
        output_schema jsonb NOT NULL,
        data jsonb NOT NULL
    ) ON COMMIT DROP;
    TRUNCATE TABLE _pkg_v2_incoming_workpools;

    CREATE TEMP TABLE IF NOT EXISTS _pkg_v2_incoming_engines (
        class_path text PRIMARY KEY,
        parent_class_path text,
        node_id text NOT NULL,
        domain text NOT NULL,
        tier text NOT NULL,
        title text NOT NULL,
        description text NOT NULL,
        owner_principal_id text NOT NULL,
        enabled boolean NOT NULL,
        is_locked boolean NOT NULL,
        allowed_surfaces text[] NOT NULL,
        input_schema jsonb NOT NULL,
        output_schema jsonb NOT NULL,
        data jsonb NOT NULL
    ) ON COMMIT DROP;
    TRUNCATE TABLE _pkg_v2_incoming_engines;

    CREATE TEMP TABLE IF NOT EXISTS _pkg_v2_incoming_profiles (
        class_path text PRIMARY KEY,
        parent_class_path text,
        node_id text NOT NULL,
        domain text NOT NULL,
        tier text NOT NULL,
        title text NOT NULL,
        description text NOT NULL,
        owner_principal_id text NOT NULL,
        enabled boolean NOT NULL,
        is_locked boolean NOT NULL,
        allowed_surfaces text[] NOT NULL,
        input_schema jsonb NOT NULL,
        output_schema jsonb NOT NULL,
        data jsonb NOT NULL
    ) ON COMMIT DROP;
    TRUNCATE TABLE _pkg_v2_incoming_profiles;

    CREATE TEMP TABLE IF NOT EXISTS _pkg_v2_incoming_seed_skills (
        class_path text PRIMARY KEY,
        parent_class_path text,
        node_id text NOT NULL,
        domain text NOT NULL,
        tier text NOT NULL,
        title text NOT NULL,
        description text NOT NULL,
        owner_principal_id text NOT NULL,
        enabled boolean NOT NULL,
        is_locked boolean NOT NULL,
        allowed_surfaces text[] NOT NULL,
        input_schema jsonb NOT NULL,
        output_schema jsonb NOT NULL,
        data jsonb NOT NULL
    ) ON COMMIT DROP;
    TRUNCATE TABLE _pkg_v2_incoming_seed_skills;

    CREATE TEMP TABLE IF NOT EXISTS _pkg_v2_incoming_auth_providers (
        class_path text PRIMARY KEY,
        parent_class_path text,
        node_id text NOT NULL,
        domain text NOT NULL,
        tier text NOT NULL,
        title text NOT NULL,
        description text NOT NULL,
        owner_principal_id text NOT NULL,
        enabled boolean NOT NULL,
        is_locked boolean NOT NULL,
        allowed_surfaces text[] NOT NULL,
        input_schema jsonb NOT NULL,
        output_schema jsonb NOT NULL,
        data jsonb NOT NULL
    ) ON COMMIT DROP;
    TRUNCATE TABLE _pkg_v2_incoming_auth_providers;

    CREATE TEMP TABLE IF NOT EXISTS _pkg_v2_prune_candidates (
        class_path text PRIMARY KEY,
        parent_class_path text,
        node_id text NOT NULL,
        kind text NOT NULL,
        path_depth int NOT NULL,
        status text NOT NULL,
        block_reason text,
        blocker_detail jsonb
    ) ON COMMIT DROP;
    TRUNCATE TABLE _pkg_v2_prune_candidates;

    FOR v_node IN SELECT jsonb_array_elements(v_nodes_arr) LOOP
        IF jsonb_typeof(v_node) <> 'object' THEN
            RAISE EXCEPTION '[1004] Each entry in bundle.nodes must be an object.';
        END IF;
        v_cp := btrim(COALESCE(v_node->>'class_path', ''));
        v_parent := NULLIF(btrim(COALESCE(v_node->>'parent_class_path', '')), '');
        IF v_parent = '$INSTANCE' THEN
            v_parent := v_inst_root;
        END IF;
        v_nid := btrim(COALESCE(v_node->>'node_id', ''));
        v_kind := btrim(COALESCE(v_node->>'kind', ''));
        v_dom := btrim(COALESCE(v_node->>'domain', ''));
        v_tier := btrim(COALESCE(v_node->>'tier', ''));
        v_title := COALESCE(v_node->>'title', '');
        v_desc := COALESCE(v_node->>'description', '');
        v_owner := NULLIF(btrim(COALESCE(v_node->>'owner_principal_id', '')), '');
        IF v_cp = '' OR v_nid = '' OR v_kind = '' OR v_dom = '' OR v_tier = '' OR btrim(v_title) = '' OR v_owner IS NULL THEN
            RAISE EXCEPTION '[1004] Incomplete node contract in bundle.nodes for class_path=% (class_path, node_id, kind, domain, tier, title, owner_principal_id required).', v_cp;
        END IF;
        IF v_scope_mode = 'domains' AND NOT (v_dom = ANY(v_domains)) THEN
            RAISE EXCEPTION '[1004] Node % has domain "%" outside declared bundle.domains.', v_cp, v_dom;
        END IF;
        IF NOT public.fn_is_managed_catalog_node(v_cp, v_kind, v_tier, v_parent) THEN
            RAISE EXCEPTION '[1004] Node % (kind=%, tier=%) is not a managed code node and cannot be imported via bundle.nodes.', v_cp, v_kind, v_tier;
        END IF;
        IF jsonb_typeof(v_node->'enabled') <> 'boolean' OR jsonb_typeof(v_node->'is_locked') <> 'boolean' THEN
            RAISE EXCEPTION '[1004] Node % requires explicit boolean enabled and is_locked.', v_cp;
        END IF;
        v_enabled := (v_node->>'enabled')::boolean;
        v_is_locked := (v_node->>'is_locked')::boolean;

        IF v_node->'allowed_surfaces' IS NULL OR jsonb_typeof(v_node->'allowed_surfaces') <> 'array' THEN
            RAISE EXCEPTION '[1004] Node % requires allowed_surfaces array.', v_cp;
        END IF;
        IF v_kind = 'workflow' THEN
            SELECT COALESCE(array_agg(x), '{}'::text[])
            INTO v_surfaces
            FROM jsonb_array_elements_text(v_node->'allowed_surfaces') AS t(x);
        ELSE
            v_surfaces := '{}'::text[];
        END IF;

        v_in_schema := COALESCE(v_node->'input_schema', '{}'::jsonb);
        v_out_schema := COALESCE(v_node->'output_schema', '{}'::jsonb);
        v_data := COALESCE(v_node->'data', '{}'::jsonb);
        IF jsonb_typeof(v_in_schema) <> 'object' OR jsonb_typeof(v_out_schema) <> 'object' OR jsonb_typeof(v_data) <> 'object' THEN
            RAISE EXCEPTION '[1004] Node % input_schema, output_schema, and data must be JSON objects.', v_cp;
        END IF;

        v_kind_rank := CASE v_kind
            WHEN 'domain' THEN 1
            WHEN 'class' THEN 2
            WHEN 'substrate' THEN 3
            WHEN 'surface' THEN 4
            WHEN 'portal' THEN 5
            WHEN 'worker' THEN 6
            WHEN 'report' THEN 8
            ELSE 7
        END;
        v_depth_sort := COALESCE(array_length(string_to_array(v_cp, '.'), 1), 1);

        INSERT INTO _pkg_v2_incoming_nodes (
            class_path, parent_class_path, node_id, kind, domain, tier, title, description,
            owner_principal_id, enabled, is_locked, allowed_surfaces, input_schema, output_schema,
            data, kind_rank, path_depth
        ) VALUES (
            v_cp, v_parent, v_nid, v_kind, v_dom, v_tier, v_title, v_desc,
            v_owner, v_enabled, v_is_locked, v_surfaces, v_in_schema, v_out_schema,
            v_data, v_kind_rank, v_depth_sort
        )
        ON CONFLICT (class_path) DO UPDATE SET
            parent_class_path = EXCLUDED.parent_class_path,
            node_id = EXCLUDED.node_id,
            kind = EXCLUDED.kind,
            domain = EXCLUDED.domain,
            tier = EXCLUDED.tier,
            title = EXCLUDED.title,
            description = EXCLUDED.description,
            owner_principal_id = EXCLUDED.owner_principal_id,
            enabled = EXCLUDED.enabled,
            is_locked = EXCLUDED.is_locked,
            allowed_surfaces = EXCLUDED.allowed_surfaces,
            input_schema = EXCLUDED.input_schema,
            output_schema = EXCLUDED.output_schema,
            data = EXCLUDED.data,
            kind_rank = EXCLUDED.kind_rank,
            path_depth = EXCLUDED.path_depth;
    END LOOP;

    FOR v_set IN SELECT jsonb_array_elements(v_settings_arr) LOOP
        IF jsonb_typeof(v_set) <> 'object' THEN
            RAISE EXCEPTION '[1004] Each entry in bundle.settings must be an object.';
        END IF;
        v_cp := btrim(COALESCE(v_set->>'class_path', ''));
        v_parent := NULLIF(btrim(COALESCE(v_set->>'parent_class_path', '')), '');
        IF v_parent = '$INSTANCE' THEN
            v_parent := v_inst_root;
        END IF;
        v_nid := btrim(COALESCE(v_set->>'node_id', ''));
        v_kind := btrim(COALESCE(v_set->>'kind', ''));
        v_dom := btrim(COALESCE(v_set->>'domain', ''));
        v_tier := btrim(COALESCE(v_set->>'tier', ''));
        v_title := COALESCE(v_set->>'title', '');
        v_desc := COALESCE(v_set->>'description', '');
        v_owner := NULLIF(btrim(COALESCE(v_set->>'owner_principal_id', '')), '');
        IF v_cp = '' OR v_nid = '' OR v_dom = '' OR v_tier = '' OR btrim(v_title) = '' OR v_owner IS NULL THEN
            RAISE EXCEPTION '[1004] Incomplete setting contract for class_path=%.', v_cp;
        END IF;
        IF NOT public.fn_is_managed_setting_node(v_cp, v_kind) THEN
            RAISE EXCEPTION '[1004] Setting % (kind=%) is not a valid domain setting node.', v_cp, v_kind;
        END IF;
        IF v_scope_mode = 'domains' AND NOT (v_dom = ANY(v_domains)) THEN
            RAISE EXCEPTION '[1004] Setting % has domain "%" outside declared bundle.domains.', v_cp, v_dom;
        END IF;
        IF jsonb_typeof(v_set->'enabled') <> 'boolean' OR jsonb_typeof(v_set->'is_locked') <> 'boolean' THEN
            RAISE EXCEPTION '[1004] Setting % requires explicit boolean enabled and is_locked.', v_cp;
        END IF;
        v_enabled := (v_set->>'enabled')::boolean;
        v_is_locked := (v_set->>'is_locked')::boolean;
        v_in_schema := COALESCE(v_set->'input_schema', '{}'::jsonb);
        v_out_schema := COALESCE(v_set->'output_schema', '{}'::jsonb);
        v_data := COALESCE(v_set->'data', '{}'::jsonb);

        INSERT INTO _pkg_v2_incoming_settings (
            class_path, parent_class_path, node_id, domain, tier, title, description,
            owner_principal_id, enabled, is_locked, allowed_surfaces, input_schema, output_schema, data
        ) VALUES (
            v_cp, v_parent, v_nid, v_dom, v_tier, v_title, v_desc,
            v_owner, v_enabled, v_is_locked, '{}'::text[], v_in_schema, v_out_schema, v_data
        )
        ON CONFLICT (class_path) DO UPDATE SET
            parent_class_path = EXCLUDED.parent_class_path,
            node_id = EXCLUDED.node_id,
            domain = EXCLUDED.domain,
            tier = EXCLUDED.tier,
            title = EXCLUDED.title,
            description = EXCLUDED.description,
            owner_principal_id = EXCLUDED.owner_principal_id,
            enabled = EXCLUDED.enabled,
            is_locked = EXCLUDED.is_locked,
            input_schema = EXCLUDED.input_schema,
            output_schema = EXCLUDED.output_schema,
            data = EXCLUDED.data;
    END LOOP;

    FOR v_mode IN SELECT jsonb_array_elements(v_modes_arr) LOOP
        IF jsonb_typeof(v_mode) <> 'object' THEN
            RAISE EXCEPTION '[1004] Each entry in bundle.modes must be an object.';
        END IF;
        v_cp := btrim(COALESCE(v_mode->>'class_path', ''));
        v_parent := NULLIF(btrim(COALESCE(v_mode->>'parent_class_path', '')), '');
        IF v_parent = '$INSTANCE' THEN
            v_parent := v_inst_root;
        END IF;
        v_nid := btrim(COALESCE(v_mode->>'node_id', ''));
        v_kind := btrim(COALESCE(v_mode->>'kind', ''));
        v_dom := btrim(COALESCE(v_mode->>'domain', ''));
        v_tier := btrim(COALESCE(v_mode->>'tier', ''));
        v_title := COALESCE(v_mode->>'title', '');
        v_desc := COALESCE(v_mode->>'description', '');
        v_owner := NULLIF(btrim(COALESCE(v_mode->>'owner_principal_id', '')), '');
        IF v_cp = '' OR v_nid = '' OR v_dom = '' OR v_tier = '' OR btrim(v_title) = '' OR v_owner IS NULL THEN
            RAISE EXCEPTION '[1004] Incomplete mode contract for class_path=%.', v_cp;
        END IF;
        IF NOT public.fn_is_managed_mode_node(v_cp, v_kind) THEN
            RAISE EXCEPTION '[1004] Mode % (kind=%) is not a valid domain mode node.', v_cp, v_kind;
        END IF;
        IF v_scope_mode = 'domains' AND NOT (v_dom = ANY(v_domains)) THEN
            RAISE EXCEPTION '[1004] Mode % has domain "%" outside declared bundle.domains.', v_cp, v_dom;
        END IF;
        IF jsonb_typeof(v_mode->'enabled') <> 'boolean' OR jsonb_typeof(v_mode->'is_locked') <> 'boolean' THEN
            RAISE EXCEPTION '[1004] Mode % requires explicit boolean enabled and is_locked.', v_cp;
        END IF;
        v_enabled := (v_mode->>'enabled')::boolean;
        v_is_locked := (v_mode->>'is_locked')::boolean;
        v_in_schema := COALESCE(v_mode->'input_schema', '{}'::jsonb);
        v_out_schema := COALESCE(v_mode->'output_schema', '{}'::jsonb);
        v_data := COALESCE(v_mode->'data', '{}'::jsonb);

        INSERT INTO _pkg_v2_incoming_modes (
            class_path, parent_class_path, node_id, domain, tier, title, description,
            owner_principal_id, enabled, is_locked, allowed_surfaces, input_schema, output_schema, data
        ) VALUES (
            v_cp, v_parent, v_nid, v_dom, v_tier, v_title, v_desc,
            v_owner, v_enabled, v_is_locked, '{}'::text[], v_in_schema, v_out_schema, v_data
        )
        ON CONFLICT (class_path) DO UPDATE SET
            parent_class_path = EXCLUDED.parent_class_path,
            node_id = EXCLUDED.node_id,
            domain = EXCLUDED.domain,
            tier = EXCLUDED.tier,
            title = EXCLUDED.title,
            description = EXCLUDED.description,
            owner_principal_id = EXCLUDED.owner_principal_id,
            enabled = EXCLUDED.enabled,
            is_locked = EXCLUDED.is_locked,
            input_schema = EXCLUDED.input_schema,
            output_schema = EXCLUDED.output_schema,
            data = EXCLUDED.data;
    END LOOP;

    FOR v_wp IN SELECT jsonb_array_elements(v_workpools_arr) LOOP
        IF jsonb_typeof(v_wp) <> 'object' THEN
            RAISE EXCEPTION '[1004] Each entry in bundle.workpools must be an object.';
        END IF;
        v_cp := btrim(COALESCE(v_wp->>'class_path', ''));
        v_parent := NULLIF(btrim(COALESCE(v_wp->>'parent_class_path', '')), '');
        IF v_parent = '$INSTANCE' THEN
            v_parent := v_inst_root;
        END IF;
        v_nid := btrim(COALESCE(v_wp->>'node_id', ''));
        v_kind := btrim(COALESCE(v_wp->>'kind', ''));
        v_dom := btrim(COALESCE(v_wp->>'domain', ''));
        v_tier := btrim(COALESCE(v_wp->>'tier', ''));
        v_title := COALESCE(v_wp->>'title', '');
        v_desc := COALESCE(v_wp->>'description', '');
        v_owner := NULLIF(btrim(COALESCE(v_wp->>'owner_principal_id', '')), '');
        IF v_cp = '' OR v_nid = '' OR v_dom = '' OR v_tier = '' OR btrim(v_title) = '' OR v_owner IS NULL THEN
            RAISE EXCEPTION '[1004] Incomplete workpool contract for class_path=%.', v_cp;
        END IF;
        IF NOT public.fn_is_managed_workpool_node(v_cp, v_kind) THEN
            RAISE EXCEPTION '[1004] Workpool % (kind=%) is not a valid managed workpool node.', v_cp, v_kind;
        END IF;
        IF v_scope_mode = 'domains' AND NOT (v_dom = ANY(v_domains)) THEN
            RAISE EXCEPTION '[1004] Workpool % has domain "%" outside declared bundle.domains.', v_cp, v_dom;
        END IF;
        IF jsonb_typeof(v_wp->'enabled') <> 'boolean' OR jsonb_typeof(v_wp->'is_locked') <> 'boolean' THEN
            RAISE EXCEPTION '[1004] Workpool % requires explicit boolean enabled and is_locked.', v_cp;
        END IF;
        v_enabled := (v_wp->>'enabled')::boolean;
        v_is_locked := (v_wp->>'is_locked')::boolean;
        v_in_schema := COALESCE(v_wp->'input_schema', '{}'::jsonb);
        v_out_schema := COALESCE(v_wp->'output_schema', '{}'::jsonb);
        v_data := COALESCE(v_wp->'data', '{}'::jsonb);

        INSERT INTO _pkg_v2_incoming_workpools (
            class_path, parent_class_path, node_id, domain, tier, title, description,
            owner_principal_id, enabled, is_locked, allowed_surfaces, input_schema, output_schema, data
        ) VALUES (
            v_cp, v_parent, v_nid, v_dom, v_tier, v_title, v_desc,
            v_owner, v_enabled, v_is_locked, '{}'::text[], v_in_schema, v_out_schema, v_data
        )
        ON CONFLICT (class_path) DO UPDATE SET
            parent_class_path = EXCLUDED.parent_class_path,
            node_id = EXCLUDED.node_id,
            domain = EXCLUDED.domain,
            tier = EXCLUDED.tier,
            title = EXCLUDED.title,
            description = EXCLUDED.description,
            owner_principal_id = EXCLUDED.owner_principal_id,
            enabled = EXCLUDED.enabled,
            is_locked = EXCLUDED.is_locked,
            input_schema = EXCLUDED.input_schema,
            output_schema = EXCLUDED.output_schema,
            data = EXCLUDED.data;
    END LOOP;

    FOR v_eng IN SELECT jsonb_array_elements(v_engines_arr) LOOP
        IF jsonb_typeof(v_eng) <> 'object' THEN
            RAISE EXCEPTION '[1004] Each entry in bundle.engines must be an object.';
        END IF;
        v_cp := btrim(COALESCE(v_eng->>'class_path', ''));
        v_parent := NULLIF(btrim(COALESCE(v_eng->>'parent_class_path', '')), '');
        IF v_parent = '$INSTANCE' THEN
            v_parent := v_inst_root;
        END IF;
        v_nid := btrim(COALESCE(v_eng->>'node_id', ''));
        v_kind := btrim(COALESCE(v_eng->>'kind', ''));
        v_dom := btrim(COALESCE(v_eng->>'domain', ''));
        v_tier := btrim(COALESCE(v_eng->>'tier', ''));
        v_title := COALESCE(v_eng->>'title', '');
        v_desc := COALESCE(v_eng->>'description', '');
        v_owner := NULLIF(btrim(COALESCE(v_eng->>'owner_principal_id', '')), '');
        IF v_cp = '' OR v_nid = '' OR v_dom = '' OR v_tier = '' OR btrim(v_title) = '' OR v_owner IS NULL THEN
            RAISE EXCEPTION '[1004] Incomplete engine contract for class_path=%.', v_cp;
        END IF;
        IF NOT public.fn_is_managed_engine_node(v_cp, v_kind) THEN
            RAISE EXCEPTION '[1004] Engine % (kind=%) is not a valid baseline seed engine node.', v_cp, v_kind;
        END IF;
        IF v_scope_mode = 'domains' AND NOT (v_dom = ANY(v_domains)) THEN
            RAISE EXCEPTION '[1004] Engine % has domain "%" outside declared bundle.domains.', v_cp, v_dom;
        END IF;
        IF jsonb_typeof(v_eng->'enabled') <> 'boolean' OR jsonb_typeof(v_eng->'is_locked') <> 'boolean' THEN
            RAISE EXCEPTION '[1004] Engine % requires explicit boolean enabled and is_locked.', v_cp;
        END IF;
        v_enabled := (v_eng->>'enabled')::boolean;
        v_is_locked := (v_eng->>'is_locked')::boolean;
        v_in_schema := COALESCE(v_eng->'input_schema', '{}'::jsonb);
        v_out_schema := COALESCE(v_eng->'output_schema', '{}'::jsonb);
        v_data := COALESCE(v_eng->'data', '{}'::jsonb);

        INSERT INTO _pkg_v2_incoming_engines (
            class_path, parent_class_path, node_id, domain, tier, title, description,
            owner_principal_id, enabled, is_locked, allowed_surfaces, input_schema, output_schema, data
        ) VALUES (
            v_cp, v_parent, v_nid, v_dom, v_tier, v_title, v_desc,
            v_owner, v_enabled, v_is_locked, ARRAY['uds', 'http', 'edge']::text[], v_in_schema, v_out_schema, v_data
        )
        ON CONFLICT (class_path) DO UPDATE SET
            parent_class_path = EXCLUDED.parent_class_path,
            node_id = EXCLUDED.node_id,
            domain = EXCLUDED.domain,
            tier = EXCLUDED.tier,
            title = EXCLUDED.title,
            description = EXCLUDED.description,
            owner_principal_id = EXCLUDED.owner_principal_id,
            enabled = EXCLUDED.enabled,
            is_locked = EXCLUDED.is_locked,
            input_schema = EXCLUDED.input_schema,
            output_schema = EXCLUDED.output_schema,
            data = EXCLUDED.data;
    END LOOP;

    FOR v_prof IN SELECT jsonb_array_elements(v_profiles_arr) LOOP
        IF jsonb_typeof(v_prof) <> 'object' THEN
            RAISE EXCEPTION '[1004] Each entry in bundle.profiles must be an object.';
        END IF;
        v_cp := btrim(COALESCE(v_prof->>'class_path', ''));
        v_parent := NULLIF(btrim(COALESCE(v_prof->>'parent_class_path', '')), '');
        IF v_parent = '$INSTANCE' THEN
            v_parent := v_inst_root;
        END IF;
        v_nid := btrim(COALESCE(v_prof->>'node_id', ''));
        v_kind := btrim(COALESCE(v_prof->>'kind', ''));
        v_dom := btrim(COALESCE(v_prof->>'domain', ''));
        v_tier := btrim(COALESCE(v_prof->>'tier', ''));
        v_title := COALESCE(v_prof->>'title', '');
        v_desc := COALESCE(v_prof->>'description', '');
        v_owner := NULLIF(btrim(COALESCE(v_prof->>'owner_principal_id', '')), '');
        IF v_cp = '' OR v_nid = '' OR v_dom = '' OR v_tier = '' OR btrim(v_title) = '' OR v_owner IS NULL THEN
            RAISE EXCEPTION '[1004] Incomplete profile contract for class_path=%.', v_cp;
        END IF;
        IF NOT public.fn_is_managed_profile_node(v_cp, v_kind) THEN
            RAISE EXCEPTION '[1004] Profile % (kind=%) is not a valid baseline seed profile node.', v_cp, v_kind;
        END IF;
        IF v_scope_mode = 'domains' AND NOT (v_dom = ANY(v_domains)) THEN
            RAISE EXCEPTION '[1004] Profile % has domain "%" outside declared bundle.domains.', v_cp, v_dom;
        END IF;
        IF jsonb_typeof(v_prof->'enabled') <> 'boolean' OR jsonb_typeof(v_prof->'is_locked') <> 'boolean' THEN
            RAISE EXCEPTION '[1004] Profile % requires explicit boolean enabled and is_locked.', v_cp;
        END IF;
        v_enabled := (v_prof->>'enabled')::boolean;
        v_is_locked := (v_prof->>'is_locked')::boolean;
        v_in_schema := COALESCE(v_prof->'input_schema', '{}'::jsonb);
        v_out_schema := COALESCE(v_prof->'output_schema', '{}'::jsonb);
        v_data := COALESCE(v_prof->'data', '{}'::jsonb);

        INSERT INTO _pkg_v2_incoming_profiles (
            class_path, parent_class_path, node_id, domain, tier, title, description,
            owner_principal_id, enabled, is_locked, allowed_surfaces, input_schema, output_schema, data
        ) VALUES (
            v_cp, v_parent, v_nid, v_dom, v_tier, v_title, v_desc,
            v_owner, v_enabled, v_is_locked, ARRAY['uds', 'http', 'edge']::text[], v_in_schema, v_out_schema, v_data
        )
        ON CONFLICT (class_path) DO UPDATE SET
            parent_class_path = EXCLUDED.parent_class_path,
            node_id = EXCLUDED.node_id,
            domain = EXCLUDED.domain,
            tier = EXCLUDED.tier,
            title = EXCLUDED.title,
            description = EXCLUDED.description,
            owner_principal_id = EXCLUDED.owner_principal_id,
            enabled = EXCLUDED.enabled,
            is_locked = EXCLUDED.is_locked,
            input_schema = EXCLUDED.input_schema,
            output_schema = EXCLUDED.output_schema,
            data = EXCLUDED.data;
    END LOOP;

    FOR v_sk IN SELECT jsonb_array_elements(v_seed_skills_arr) LOOP
        IF jsonb_typeof(v_sk) <> 'object' THEN
            RAISE EXCEPTION '[1004] Each entry in bundle.seed_skills must be an object.';
        END IF;
        v_cp := btrim(COALESCE(v_sk->>'class_path', ''));
        v_parent := NULLIF(btrim(COALESCE(v_sk->>'parent_class_path', '')), '');
        IF v_parent = '$INSTANCE' THEN
            v_parent := v_inst_root;
        END IF;
        v_nid := btrim(COALESCE(v_sk->>'node_id', ''));
        v_kind := btrim(COALESCE(v_sk->>'kind', ''));
        v_dom := btrim(COALESCE(v_sk->>'domain', ''));
        v_tier := btrim(COALESCE(v_sk->>'tier', ''));
        v_title := COALESCE(v_sk->>'title', '');
        v_desc := COALESCE(v_sk->>'description', '');
        v_owner := NULLIF(btrim(COALESCE(v_sk->>'owner_principal_id', '')), '');
        IF v_cp = '' OR v_nid = '' OR v_dom = '' OR v_tier = '' OR btrim(v_title) = '' OR v_owner IS NULL THEN
            RAISE EXCEPTION '[1004] Incomplete seed skill contract for class_path=%.', v_cp;
        END IF;
        IF NOT public.fn_is_seed_only_skill_node(v_cp, v_kind) THEN
            RAISE EXCEPTION '[1004] Skill % (kind=%) is not a valid seed-only system skill node.', v_cp, v_kind;
        END IF;
        IF v_scope_mode = 'domains' AND NOT (v_dom = ANY(v_domains)) THEN
            RAISE EXCEPTION '[1004] Skill % has domain "%" outside declared bundle.domains.', v_cp, v_dom;
        END IF;
        IF jsonb_typeof(v_sk->'enabled') <> 'boolean' OR jsonb_typeof(v_sk->'is_locked') <> 'boolean' THEN
            RAISE EXCEPTION '[1004] Skill % requires explicit boolean enabled and is_locked.', v_cp;
        END IF;
        v_enabled := (v_sk->>'enabled')::boolean;
        v_is_locked := (v_sk->>'is_locked')::boolean;
        v_in_schema := COALESCE(v_sk->'input_schema', '{}'::jsonb);
        v_out_schema := COALESCE(v_sk->'output_schema', '{}'::jsonb);
        v_data := COALESCE(v_sk->'data', '{}'::jsonb);

        INSERT INTO _pkg_v2_incoming_seed_skills (
            class_path, parent_class_path, node_id, domain, tier, title, description,
            owner_principal_id, enabled, is_locked, allowed_surfaces, input_schema, output_schema, data
        ) VALUES (
            v_cp, v_parent, v_nid, v_dom, v_tier, v_title, v_desc,
            v_owner, v_enabled, v_is_locked, ARRAY['uds', 'http', 'edge']::text[], v_in_schema, v_out_schema, v_data
        )
        ON CONFLICT (class_path) DO UPDATE SET
            parent_class_path = EXCLUDED.parent_class_path,
            node_id = EXCLUDED.node_id,
            domain = EXCLUDED.domain,
            tier = EXCLUDED.tier,
            title = EXCLUDED.title,
            description = EXCLUDED.description,
            owner_principal_id = EXCLUDED.owner_principal_id,
            enabled = EXCLUDED.enabled,
            is_locked = EXCLUDED.is_locked,
            input_schema = EXCLUDED.input_schema,
            output_schema = EXCLUDED.output_schema,
            data = EXCLUDED.data;
    END LOOP;

    FOR v_ap IN SELECT jsonb_array_elements(v_auth_providers_arr) LOOP
        IF jsonb_typeof(v_ap) <> 'object' THEN
            RAISE EXCEPTION '[1004] Each entry in bundle.auth_providers must be an object.';
        END IF;
        v_cp := btrim(COALESCE(v_ap->>'class_path', ''));
        v_parent := NULLIF(btrim(COALESCE(v_ap->>'parent_class_path', '')), '');
        IF v_parent = '$INSTANCE' THEN
            v_parent := v_inst_root;
        END IF;
        v_nid := btrim(COALESCE(v_ap->>'node_id', ''));
        v_kind := btrim(COALESCE(v_ap->>'kind', ''));
        v_dom := btrim(COALESCE(v_ap->>'domain', ''));
        v_tier := btrim(COALESCE(v_ap->>'tier', ''));
        v_title := COALESCE(v_ap->>'title', '');
        v_desc := COALESCE(v_ap->>'description', '');
        v_owner := NULLIF(btrim(COALESCE(v_ap->>'owner_principal_id', '')), '');
        IF v_cp = '' OR v_nid = '' OR v_dom = '' OR v_tier = '' OR btrim(v_title) = '' OR v_owner IS NULL THEN
            RAISE EXCEPTION '[1004] Incomplete auth_provider contract for class_path=%.', v_cp;
        END IF;
        IF NOT public.fn_is_seed_auth_provider_node(v_cp, v_kind) THEN
            RAISE EXCEPTION '[1004] Auth provider % (kind=%) is not a valid seed auth provider node.', v_cp, v_kind;
        END IF;
        IF v_scope_mode = 'domains' AND NOT (v_dom = ANY(v_domains)) THEN
            RAISE EXCEPTION '[1004] Auth provider % has domain "%" outside declared bundle.domains.', v_cp, v_dom;
        END IF;
        IF jsonb_typeof(v_ap->'enabled') <> 'boolean' OR jsonb_typeof(v_ap->'is_locked') <> 'boolean' THEN
            RAISE EXCEPTION '[1004] Auth provider % requires explicit boolean enabled and is_locked.', v_cp;
        END IF;
        v_enabled := (v_ap->>'enabled')::boolean;
        v_is_locked := (v_ap->>'is_locked')::boolean;
        v_in_schema := COALESCE(v_ap->'input_schema', '{}'::jsonb);
        v_out_schema := COALESCE(v_ap->'output_schema', '{}'::jsonb);
        v_data := COALESCE(v_ap->'data', '{}'::jsonb);

        INSERT INTO _pkg_v2_incoming_auth_providers (
            class_path, parent_class_path, node_id, domain, tier, title, description,
            owner_principal_id, enabled, is_locked, allowed_surfaces, input_schema, output_schema, data
        ) VALUES (
            v_cp, v_parent, v_nid, v_dom, v_tier, v_title, v_desc,
            v_owner, v_enabled, v_is_locked, ARRAY['uds', 'http', 'edge']::text[], v_in_schema, v_out_schema, v_data
        )
        ON CONFLICT (class_path) DO UPDATE SET
            parent_class_path = EXCLUDED.parent_class_path,
            node_id = EXCLUDED.node_id,
            domain = EXCLUDED.domain,
            tier = EXCLUDED.tier,
            title = EXCLUDED.title,
            description = EXCLUDED.description,
            owner_principal_id = EXCLUDED.owner_principal_id,
            enabled = EXCLUDED.enabled,
            is_locked = EXCLUDED.is_locked,
            input_schema = EXCLUDED.input_schema,
            output_schema = EXCLUDED.output_schema,
            data = EXCLUDED.data;
    END LOOP;

    -- Diff managed nodes
    FOR v_rec IN
        SELECT * FROM _pkg_v2_incoming_nodes
        ORDER BY kind_rank ASC, path_depth ASC, class_path ASC
    LOOP
        SELECT * INTO v_cur FROM public.catalog_nodes WHERE class_path = v_rec.class_path;
        v_found := FOUND;
        IF NOT v_found THEN
            v_to_insert := v_to_insert || jsonb_build_array(jsonb_build_object(
                'class_path', v_rec.class_path,
                'kind', v_rec.kind,
                'domain', v_rec.domain
            ));
        ELSE
            IF v_cur.pack_seal IS NOT NULL OR public.fn_is_sealed_node(v_cur.class_path) THEN
                RAISE EXCEPTION '[1005] Cannot overwrite sealed commercial pack node ''%'' with an unsigned bundle.', v_cur.class_path;
            END IF;
            IF v_rec.kind = 'persona' THEN
                v_eff_data := v_rec.data
                    || CASE WHEN jsonb_exists(v_cur.data, 'npub') THEN jsonb_build_object('npub', v_cur.data->'npub') ELSE '{}'::jsonb END
                    || CASE WHEN jsonb_exists(v_cur.data, 'npubs') THEN jsonb_build_object('npubs', v_cur.data->'npubs') ELSE '{}'::jsonb END;
            ELSIF v_rec.kind = 'worker' THEN
                v_eff_data := v_rec.data
                    || CASE WHEN COALESCE(btrim(v_cur.data->>'public_host'), '') <> ''
                            THEN jsonb_build_object('public_host', v_cur.data->'public_host') ELSE '{}'::jsonb END
                    || CASE WHEN v_rec.class_path = 'http.portal' AND COALESCE(btrim(v_cur.data->>'default_shell'), '') <> ''
                            THEN jsonb_build_object('default_shell', v_cur.data->'default_shell') ELSE '{}'::jsonb END
                    || CASE WHEN v_rec.class_path = 'http.portal' AND COALESCE(btrim(v_cur.data->>'default_theme'), '') <> ''
                            THEN jsonb_build_object('default_theme', v_cur.data->'default_theme') ELSE '{}'::jsonb END
                    || CASE WHEN v_rec.class_path = 'http.portal' AND COALESCE(btrim(v_cur.data->>'brand_accent'), '') <> ''
                            THEN jsonb_build_object('brand_accent', v_cur.data->'brand_accent') ELSE '{}'::jsonb END;
            ELSIF v_rec.kind = 'auth_provider' THEN
                v_eff_data := v_rec.data
                    || CASE WHEN COALESCE(btrim(v_cur.data->>'redirect_base_url'), '') <> ''
                            THEN jsonb_build_object('redirect_base_url', v_cur.data->'redirect_base_url') ELSE '{}'::jsonb END
                    || CASE WHEN COALESCE(btrim(v_cur.data->>'unmapped_role_policy'), '') <> ''
                            THEN jsonb_build_object('unmapped_role_policy', v_cur.data->'unmapped_role_policy') ELSE '{}'::jsonb END;
            ELSE
                v_eff_data := v_rec.data;
            END IF;

            v_eff_enabled := CASE
                WHEN v_rec.class_path = 'http.caddy' AND v_rec.kind = 'worker' THEN v_cur.enabled
                ELSE v_rec.enabled
            END;
            v_needs_upd := (
                v_cur.parent_class_path IS DISTINCT FROM v_rec.parent_class_path
                OR v_cur.node_id IS DISTINCT FROM v_rec.node_id
                OR v_cur.kind IS DISTINCT FROM v_rec.kind
                OR v_cur.domain IS DISTINCT FROM v_rec.domain
                OR v_cur.tier IS DISTINCT FROM v_rec.tier
                OR v_cur.title IS DISTINCT FROM v_rec.title
                OR v_cur.description IS DISTINCT FROM v_rec.description
                OR v_cur.owner_principal_id IS DISTINCT FROM v_rec.owner_principal_id
                OR v_cur.enabled IS DISTINCT FROM v_eff_enabled
                OR v_cur.is_locked IS DISTINCT FROM v_rec.is_locked
                OR v_cur.allowed_surfaces IS DISTINCT FROM v_rec.allowed_surfaces
                OR v_cur.input_schema IS DISTINCT FROM v_rec.input_schema
                OR v_cur.output_schema IS DISTINCT FROM v_rec.output_schema
                OR v_cur.data IS DISTINCT FROM v_eff_data
            );
            IF v_needs_upd THEN
                v_to_update := v_to_update || jsonb_build_array(jsonb_build_object(
                    'class_path', v_rec.class_path,
                    'kind', v_rec.kind,
                    'domain', v_rec.domain
                ));
            END IF;
        END IF;
    END LOOP;

    -- Diff settings (preserve live value; sync title/description & validated schema metadata, Option A on conflict)
    FOR v_rec IN
        SELECT * FROM _pkg_v2_incoming_settings
        ORDER BY class_path ASC
    LOOP
        SELECT * INTO v_cur FROM public.catalog_nodes WHERE class_path = v_rec.class_path;
        IF NOT FOUND THEN
            v_to_seed_settings := v_to_seed_settings || jsonb_build_array(v_rec.class_path);
        ELSE
            IF v_cur.pack_seal IS NOT NULL OR public.fn_is_sealed_node(v_cur.class_path) THEN
                RAISE EXCEPTION '[1005] Cannot overwrite sealed commercial pack setting ''%'' with an unsigned bundle.', v_cur.class_path;
            END IF;
            v_to_keep_settings := v_to_keep_settings || jsonb_build_array(v_rec.class_path);
            v_cand_data := jsonb_set(v_rec.data, '{value}', COALESCE(v_cur.data->'value', 'null'::jsonb), true);
            v_meta_err := public.fn_setting_value_error(v_cand_data);
            IF v_meta_err = '' THEN
                v_eff_data := v_cand_data;
            ELSE
                v_eff_data := v_cur.data;
                IF jsonb_exists(v_rec.data, 'description') THEN
                    v_eff_data := jsonb_set(v_eff_data, '{description}', v_rec.data->'description', true);
                    IF public.fn_setting_value_error(v_eff_data) <> '' THEN
                        v_eff_data := v_cur.data;
                    END IF;
                END IF;
                v_setting_metadata_warnings := v_setting_metadata_warnings || jsonb_build_array(jsonb_build_object(
                    'class_path', v_rec.class_path,
                    'reason', v_meta_err,
                    'kept_value', v_cur.data->'value'
                ));
            END IF;

            IF v_cur.title IS DISTINCT FROM v_rec.title
               OR v_cur.description IS DISTINCT FROM v_rec.description
               OR v_cur.data IS DISTINCT FROM v_eff_data THEN
                v_to_update_setting_metadata := v_to_update_setting_metadata || jsonb_build_array(v_rec.class_path);
            END IF;
        END IF;
    END LOOP;

    -- Diff modes (seed-if-missing; existing modes always preserved across upgrades)
    FOR v_rec IN
        SELECT * FROM _pkg_v2_incoming_modes
        ORDER BY class_path ASC
    LOOP
        IF EXISTS (SELECT 1 FROM public.catalog_nodes WHERE class_path = v_rec.class_path) THEN
            v_to_keep_modes := v_to_keep_modes || jsonb_build_array(v_rec.class_path);
        ELSE
            v_to_seed_modes := v_to_seed_modes || jsonb_build_array(v_rec.class_path);
        END IF;
    END LOOP;

    -- Diff workpools (seed-if-missing; existing workpools always preserved across upgrades)
    FOR v_rec IN
        SELECT * FROM _pkg_v2_incoming_workpools
        ORDER BY class_path ASC
    LOOP
        IF EXISTS (SELECT 1 FROM public.catalog_nodes WHERE class_path = v_rec.class_path) THEN
            v_to_keep_workpools := v_to_keep_workpools || jsonb_build_array(v_rec.class_path);
        ELSE
            v_to_seed_workpools := v_to_seed_workpools || jsonb_build_array(v_rec.class_path);
        END IF;
    END LOOP;

    -- Diff engines (seed-if-missing; existing host engines never overwritten/pruned)
    FOR v_rec IN
        SELECT * FROM _pkg_v2_incoming_engines
        ORDER BY class_path ASC
    LOOP
        IF EXISTS (SELECT 1 FROM public.catalog_nodes WHERE class_path = v_rec.class_path) THEN
            v_to_keep_engines := v_to_keep_engines || jsonb_build_array(v_rec.class_path);
        ELSE
            v_to_seed_engines := v_to_seed_engines || jsonb_build_array(v_rec.class_path);
        END IF;
    END LOOP;

    -- Diff profiles (seed-if-missing; existing host profiles never overwritten/pruned)
    FOR v_rec IN
        SELECT * FROM _pkg_v2_incoming_profiles
        ORDER BY class_path ASC
    LOOP
        IF EXISTS (SELECT 1 FROM public.catalog_nodes WHERE class_path = v_rec.class_path) THEN
            v_to_keep_profiles := v_to_keep_profiles || jsonb_build_array(v_rec.class_path);
        ELSE
            v_to_seed_profiles := v_to_seed_profiles || jsonb_build_array(v_rec.class_path);
        END IF;
    END LOOP;

    -- Diff seed-only system skills (cognition.skill.core_agent_protocol)
    FOR v_rec IN
        SELECT * FROM _pkg_v2_incoming_seed_skills
        ORDER BY class_path ASC
    LOOP
        IF EXISTS (SELECT 1 FROM public.catalog_nodes WHERE class_path = v_rec.class_path) THEN
            v_to_keep_skills := v_to_keep_skills || jsonb_build_array(v_rec.class_path);
        ELSE
            v_to_seed_skills := v_to_seed_skills || jsonb_build_array(v_rec.class_path);
        END IF;
    END LOOP;

    -- Diff seed-if-missing auth provider entities (identity.provider.oidc_default)
    FOR v_rec IN
        SELECT * FROM _pkg_v2_incoming_auth_providers
        ORDER BY class_path ASC
    LOOP
        IF EXISTS (SELECT 1 FROM public.catalog_nodes WHERE class_path = v_rec.class_path) THEN
            v_to_keep_auth_providers := v_to_keep_auth_providers || jsonb_build_array(v_rec.class_path);
        ELSE
            v_to_seed_auth_providers := v_to_seed_auth_providers || jsonb_build_array(v_rec.class_path);
        END IF;
    END LOOP;

    -- Compute sync_scoped prune candidates & blocked prunes
    IF p_import_mode = 'sync_scoped' THEN
        INSERT INTO _pkg_v2_prune_candidates (class_path, parent_class_path, node_id, kind, path_depth, status)
        SELECT
            c.class_path,
            c.parent_class_path,
            c.node_id,
            c.kind,
            COALESCE(array_length(string_to_array(c.class_path, '.'), 1), 1),
            'prune'
        FROM public.catalog_nodes c
        WHERE public.fn_is_managed_catalog_node(c.class_path, c.kind, c.tier, c.parent_class_path)
          AND c.pack_seal IS NULL
          AND NOT public.fn_is_sealed_node(c.class_path)
          AND NOT public.fn_is_installed_pack_node(c.class_path, c.domain)
          AND (v_scope_mode = 'full_system' OR c.domain = ANY(v_domains))
          AND NOT EXISTS (SELECT 1 FROM _pkg_v2_incoming_nodes inc WHERE inc.class_path = c.class_path);

        FOR v_rec IN SELECT class_path FROM _pkg_v2_prune_candidates WHERE kind = 'entity' LOOP
            SELECT COUNT(*)::int INTO v_live_cnt
            FROM public.data_records dr
            WHERE dr.class_path = v_rec.class_path;
            IF v_live_cnt > 0 THEN
                UPDATE _pkg_v2_prune_candidates
                SET status = 'blocked',
                    block_reason = 'live_data_records',
                    blocker_detail = jsonb_build_object('live_row_count', v_live_cnt)
                WHERE class_path = v_rec.class_path;
            END IF;
        END LOOP;

        LOOP
            v_changed := false;
            FOR v_rec IN
                SELECT pc.class_path
                FROM _pkg_v2_prune_candidates pc
                WHERE pc.status = 'prune'
                ORDER BY pc.path_depth DESC, pc.class_path DESC
            LOOP
                SELECT jsonb_agg(ch.class_path ORDER BY ch.class_path)
                INTO v_child_blockers
                FROM public.catalog_nodes ch
                WHERE COALESCE(
                    (SELECT inc.parent_class_path FROM _pkg_v2_incoming_nodes inc WHERE inc.class_path = ch.class_path),
                    ch.parent_class_path
                ) = v_rec.class_path
                  AND NOT EXISTS (
                      SELECT 1
                      FROM _pkg_v2_prune_candidates pc2
                      WHERE pc2.class_path = ch.class_path
                        AND pc2.status = 'prune'
                  );
                IF v_child_blockers IS NOT NULL AND jsonb_array_length(v_child_blockers) > 0 THEN
                    UPDATE _pkg_v2_prune_candidates
                    SET status = 'blocked',
                        block_reason = 'live_children',
                        blocker_detail = jsonb_build_object('children', v_child_blockers)
                    WHERE class_path = v_rec.class_path;
                    v_changed := true;
                END IF;
            END LOOP;
            EXIT WHEN NOT v_changed;
        END LOOP;

        SELECT COALESCE(jsonb_agg(jsonb_build_object(
            'class_path', class_path,
            'kind', kind
        ) ORDER BY path_depth DESC, class_path DESC), '[]'::jsonb)
        INTO v_to_prune
        FROM _pkg_v2_prune_candidates
        WHERE status = 'prune';

        SELECT COALESCE(jsonb_agg(jsonb_build_object(
            'class_path', class_path,
            'kind', kind,
            'reason', block_reason,
            'detail', blocker_detail
        ) ORDER BY class_path ASC), '[]'::jsonb)
        INTO v_blocked_prunes
        FROM _pkg_v2_prune_candidates
        WHERE status = 'blocked';
    END IF;

    IF p_dry_run THEN
        RETURN jsonb_build_object(
            'status', 'dry_run',
            'bundle_version', '2.0',
            'import_mode', p_import_mode,
            'scope_mode', v_scope_mode,
            'domains', to_jsonb(COALESCE(v_domains, '{}'::text[])),
            'counts', jsonb_build_object(
                'to_insert', jsonb_array_length(v_to_insert),
                'to_update', jsonb_array_length(v_to_update),
                'to_seed_settings', jsonb_array_length(v_to_seed_settings),
                'to_keep_settings', jsonb_array_length(v_to_keep_settings),
                'to_update_setting_metadata', jsonb_array_length(v_to_update_setting_metadata),
                'to_seed_modes', jsonb_array_length(v_to_seed_modes),
                'to_keep_modes', jsonb_array_length(v_to_keep_modes),
                'to_seed_workpools', jsonb_array_length(v_to_seed_workpools),
                'to_keep_workpools', jsonb_array_length(v_to_keep_workpools),
                'to_seed_engines', jsonb_array_length(v_to_seed_engines),
                'to_keep_engines', jsonb_array_length(v_to_keep_engines),
                'to_seed_profiles', jsonb_array_length(v_to_seed_profiles),
                'to_keep_profiles', jsonb_array_length(v_to_keep_profiles),
                'to_seed_skills', jsonb_array_length(v_to_seed_skills),
                'to_keep_skills', jsonb_array_length(v_to_keep_skills),
                'to_seed_auth_providers', jsonb_array_length(v_to_seed_auth_providers),
                'to_keep_auth_providers', jsonb_array_length(v_to_keep_auth_providers),
                'to_prune', jsonb_array_length(v_to_prune),
                'blocked_prunes', jsonb_array_length(v_blocked_prunes)
            ) || CASE WHEN v_ui_asset_cnt > 0 THEN jsonb_build_object('ui_assets', v_ui_asset_cnt) ELSE '{}'::jsonb END,
            'to_insert', v_to_insert,
            'to_update', v_to_update,
            'to_seed_settings', v_to_seed_settings,
            'to_keep_settings', v_to_keep_settings,
            'to_update_setting_metadata', v_to_update_setting_metadata,
            'setting_metadata_warnings', v_setting_metadata_warnings,
            'to_seed_modes', v_to_seed_modes,
            'to_keep_modes', v_to_keep_modes,
            'to_seed_workpools', v_to_seed_workpools,
            'to_keep_workpools', v_to_keep_workpools,
            'to_seed_engines', v_to_seed_engines,
            'to_keep_engines', v_to_keep_engines,
            'to_seed_profiles', v_to_seed_profiles,
            'to_keep_profiles', v_to_keep_profiles,
            'to_seed_skills', v_to_seed_skills,
            'to_keep_skills', v_to_keep_skills,
            'to_seed_auth_providers', v_to_seed_auth_providers,
            'to_keep_auth_providers', v_to_keep_auth_providers,
            'to_prune', v_to_prune,
            'blocked_prunes', v_blocked_prunes
        ) || CASE WHEN v_ui_asset_cnt > 0 THEN jsonb_build_object('ui_assets_to_upsert', v_ui_asset_names) ELSE '{}'::jsonb END;
    END IF;

    IF jsonb_array_length(v_blocked_prunes) > 0 THEN
        RAISE EXCEPTION '[1009] Blocked prunes detected during sync_scoped import: %', v_blocked_prunes::text;
    END IF;

    FOR v_rec IN SELECT class_path, node_id FROM _pkg_v2_incoming_nodes LOOP
        SELECT pc.class_path INTO v_holder_cp
        FROM public.catalog_nodes cn
        JOIN _pkg_v2_prune_candidates pc ON pc.class_path = cn.class_path AND pc.status = 'prune'
        WHERE cn.node_id = v_rec.node_id
          AND cn.class_path <> v_rec.class_path
        LIMIT 1;
        IF v_holder_cp IS NOT NULL THEN
            UPDATE public.catalog_nodes
            SET node_id = node_id || '__pruning_' || substr(md5(class_path), 1, 8)
            WHERE class_path = v_holder_cp;
        END IF;
    END LOOP;

    -- Phase 1: Parents-first managed code upsert
    FOR v_rec IN
        SELECT * FROM _pkg_v2_incoming_nodes
        ORDER BY kind_rank ASC, path_depth ASC, class_path ASC
    LOOP
        SELECT * INTO v_cur FROM public.catalog_nodes WHERE class_path = v_rec.class_path;
        IF NOT FOUND THEN
            INSERT INTO public.catalog_nodes (
                class_path, parent_class_path, node_id, kind, domain, tier,
                title, description, owner_principal_id, version_num, enabled,
                is_locked, allowed_surfaces, input_schema, output_schema, data,
                created_at, updated_at
            ) VALUES (
                v_rec.class_path, v_rec.parent_class_path, v_rec.node_id, v_rec.kind, v_rec.domain, v_rec.tier,
                v_rec.title, v_rec.description, v_rec.owner_principal_id, 1, v_rec.enabled,
                v_rec.is_locked, v_rec.allowed_surfaces, v_rec.input_schema, v_rec.output_schema, v_rec.data,
                EXTRACT(EPOCH FROM clock_timestamp()), EXTRACT(EPOCH FROM clock_timestamp())
            );
            v_inserted_out := v_inserted_out || jsonb_build_array(jsonb_build_object(
                'class_path', v_rec.class_path,
                'kind', v_rec.kind,
                'domain', v_rec.domain
            ));
        ELSE
            IF v_rec.kind = 'persona' THEN
                v_eff_data := v_rec.data
                    || CASE WHEN jsonb_exists(v_cur.data, 'npub') THEN jsonb_build_object('npub', v_cur.data->'npub') ELSE '{}'::jsonb END
                    || CASE WHEN jsonb_exists(v_cur.data, 'npubs') THEN jsonb_build_object('npubs', v_cur.data->'npubs') ELSE '{}'::jsonb END;
            ELSIF v_rec.kind = 'worker' THEN
                v_eff_data := v_rec.data
                    || CASE WHEN COALESCE(btrim(v_cur.data->>'public_host'), '') <> ''
                            THEN jsonb_build_object('public_host', v_cur.data->'public_host') ELSE '{}'::jsonb END
                    || CASE WHEN v_rec.class_path = 'http.portal' AND COALESCE(btrim(v_cur.data->>'default_shell'), '') <> ''
                            THEN jsonb_build_object('default_shell', v_cur.data->'default_shell') ELSE '{}'::jsonb END
                    || CASE WHEN v_rec.class_path = 'http.portal' AND COALESCE(btrim(v_cur.data->>'default_theme'), '') <> ''
                            THEN jsonb_build_object('default_theme', v_cur.data->'default_theme') ELSE '{}'::jsonb END
                    || CASE WHEN v_rec.class_path = 'http.portal' AND COALESCE(btrim(v_cur.data->>'brand_accent'), '') <> ''
                            THEN jsonb_build_object('brand_accent', v_cur.data->'brand_accent') ELSE '{}'::jsonb END;
            ELSIF v_rec.kind = 'auth_provider' THEN
                v_eff_data := v_rec.data
                    || CASE WHEN COALESCE(btrim(v_cur.data->>'redirect_base_url'), '') <> ''
                            THEN jsonb_build_object('redirect_base_url', v_cur.data->'redirect_base_url') ELSE '{}'::jsonb END
                    || CASE WHEN COALESCE(btrim(v_cur.data->>'unmapped_role_policy'), '') <> ''
                            THEN jsonb_build_object('unmapped_role_policy', v_cur.data->'unmapped_role_policy') ELSE '{}'::jsonb END;
            ELSE
                v_eff_data := v_rec.data;
            END IF;

            v_eff_enabled := CASE
                WHEN v_rec.class_path = 'http.caddy' AND v_rec.kind = 'worker' THEN v_cur.enabled
                ELSE v_rec.enabled
            END;
            IF (
                v_cur.parent_class_path IS DISTINCT FROM v_rec.parent_class_path
                OR v_cur.node_id IS DISTINCT FROM v_rec.node_id
                OR v_cur.kind IS DISTINCT FROM v_rec.kind
                OR v_cur.domain IS DISTINCT FROM v_rec.domain
                OR v_cur.tier IS DISTINCT FROM v_rec.tier
                OR v_cur.title IS DISTINCT FROM v_rec.title
                OR v_cur.description IS DISTINCT FROM v_rec.description
                OR v_cur.owner_principal_id IS DISTINCT FROM v_rec.owner_principal_id
                OR v_cur.enabled IS DISTINCT FROM v_eff_enabled
                OR v_cur.is_locked IS DISTINCT FROM v_rec.is_locked
                OR v_cur.allowed_surfaces IS DISTINCT FROM v_rec.allowed_surfaces
                OR v_cur.input_schema IS DISTINCT FROM v_rec.input_schema
                OR v_cur.output_schema IS DISTINCT FROM v_rec.output_schema
                OR v_cur.data IS DISTINCT FROM v_eff_data
            ) THEN
                UPDATE public.catalog_nodes
                SET parent_class_path = v_rec.parent_class_path,
                    node_id = v_rec.node_id,
                    kind = v_rec.kind,
                    domain = v_rec.domain,
                    tier = v_rec.tier,
                    title = v_rec.title,
                    description = v_rec.description,
                    owner_principal_id = v_rec.owner_principal_id,
                    enabled = v_eff_enabled,
                    is_locked = v_rec.is_locked,
                    allowed_surfaces = v_rec.allowed_surfaces,
                    input_schema = v_rec.input_schema,
                    output_schema = v_rec.output_schema,
                    data = v_eff_data,
                    updated_at = EXTRACT(EPOCH FROM clock_timestamp())
                WHERE class_path = v_rec.class_path;
                v_updated_out := v_updated_out || jsonb_build_array(jsonb_build_object(
                    'class_path', v_rec.class_path,
                    'kind', v_rec.kind,
                    'domain', v_rec.domain
                ));
            END IF;
        END IF;
    END LOOP;

    -- Phase 2: Seed new domain settings; sync schema metadata (title/description/min/max/allowed_values/value_type) preserving live value
    v_setting_metadata_warnings := '[]'::jsonb;
    FOR v_rec IN SELECT * FROM _pkg_v2_incoming_settings ORDER BY class_path ASC LOOP
        SELECT * INTO v_cur FROM public.catalog_nodes WHERE class_path = v_rec.class_path;
        IF NOT FOUND THEN
            INSERT INTO public.catalog_nodes (
                class_path, parent_class_path, node_id, kind, domain, tier,
                title, description, owner_principal_id, version_num, enabled,
                is_locked, allowed_surfaces, input_schema, output_schema, data,
                created_at, updated_at
            ) VALUES (
                v_rec.class_path, v_rec.parent_class_path, v_rec.node_id, 'setting', v_rec.domain, v_rec.tier,
                v_rec.title, v_rec.description, v_rec.owner_principal_id, 1, v_rec.enabled,
                v_rec.is_locked, '{}'::text[], v_rec.input_schema, v_rec.output_schema, v_rec.data,
                EXTRACT(EPOCH FROM clock_timestamp()), EXTRACT(EPOCH FROM clock_timestamp())
            );
            v_seeded_out := v_seeded_out || jsonb_build_array(v_rec.class_path);
        ELSE
            v_kept_out := v_kept_out || jsonb_build_array(v_rec.class_path);
            v_cand_data := jsonb_set(v_rec.data, '{value}', COALESCE(v_cur.data->'value', 'null'::jsonb), true);
            v_meta_err := public.fn_setting_value_error(v_cand_data);
            IF v_meta_err = '' THEN
                v_eff_data := v_cand_data;
            ELSE
                v_eff_data := v_cur.data;
                IF jsonb_exists(v_rec.data, 'description') THEN
                    v_eff_data := jsonb_set(v_eff_data, '{description}', v_rec.data->'description', true);
                    IF public.fn_setting_value_error(v_eff_data) <> '' THEN
                        v_eff_data := v_cur.data;
                    END IF;
                END IF;
                v_setting_metadata_warnings := v_setting_metadata_warnings || jsonb_build_array(jsonb_build_object(
                    'class_path', v_rec.class_path,
                    'reason', v_meta_err,
                    'kept_value', v_cur.data->'value'
                ));
            END IF;
            IF v_cur.title IS DISTINCT FROM v_rec.title
               OR v_cur.description IS DISTINCT FROM v_rec.description
               OR v_cur.data IS DISTINCT FROM v_eff_data THEN
                UPDATE public.catalog_nodes
                SET title = v_rec.title,
                    description = v_rec.description,
                    data = v_eff_data,
                    updated_at = EXTRACT(EPOCH FROM clock_timestamp())
                WHERE class_path = v_rec.class_path;
                v_updated_setting_metadata_out := v_updated_setting_metadata_out || jsonb_build_array(v_rec.class_path);
            END IF;
        END IF;
    END LOOP;

    -- Phase 2b: Seed-if-missing operating mode definitions/overrides
    FOR v_rec IN SELECT * FROM _pkg_v2_incoming_modes ORDER BY class_path ASC LOOP
        INSERT INTO public.catalog_nodes (
            class_path, parent_class_path, node_id, kind, domain, tier,
            title, description, owner_principal_id, version_num, enabled,
            is_locked, allowed_surfaces, input_schema, output_schema, data,
            created_at, updated_at
        ) VALUES (
            v_rec.class_path, v_rec.parent_class_path, v_rec.node_id, 'mode', v_rec.domain, v_rec.tier,
            v_rec.title, v_rec.description, v_rec.owner_principal_id, 1, v_rec.enabled,
            v_rec.is_locked, '{}'::text[], v_rec.input_schema, v_rec.output_schema, v_rec.data,
            EXTRACT(EPOCH FROM clock_timestamp()), EXTRACT(EPOCH FROM clock_timestamp())
        )
        ON CONFLICT (class_path) DO NOTHING;
        IF FOUND THEN
            v_seeded_modes_out := v_seeded_modes_out || jsonb_build_array(v_rec.class_path);
        ELSE
            v_kept_modes_out := v_kept_modes_out || jsonb_build_array(v_rec.class_path);
        END IF;
    END LOOP;

    -- Phase 2c: Seed-if-missing baseline managed workpool
    FOR v_rec IN SELECT * FROM _pkg_v2_incoming_workpools ORDER BY class_path ASC LOOP
        INSERT INTO public.catalog_nodes (
            class_path, parent_class_path, node_id, kind, domain, tier,
            title, description, owner_principal_id, version_num, enabled,
            is_locked, allowed_surfaces, input_schema, output_schema, data,
            created_at, updated_at
        ) VALUES (
            v_rec.class_path, v_rec.parent_class_path, v_rec.node_id, 'workpool', v_rec.domain, v_rec.tier,
            v_rec.title, v_rec.description, v_rec.owner_principal_id, 1, v_rec.enabled,
            v_rec.is_locked, '{}'::text[], v_rec.input_schema, v_rec.output_schema, v_rec.data,
            EXTRACT(EPOCH FROM clock_timestamp()), EXTRACT(EPOCH FROM clock_timestamp())
        )
        ON CONFLICT (class_path) DO NOTHING;
        IF FOUND THEN
            v_seeded_workpools_out := v_seeded_workpools_out || jsonb_build_array(v_rec.class_path);
        ELSE
            v_kept_workpools_out := v_kept_workpools_out || jsonb_build_array(v_rec.class_path);
        END IF;
    END LOOP;

    -- Phase 2d: Seed-if-missing baseline cognitive engines (before profiles)
    FOR v_rec IN SELECT * FROM _pkg_v2_incoming_engines ORDER BY class_path ASC LOOP
        INSERT INTO public.catalog_nodes (
            class_path, parent_class_path, node_id, kind, domain, tier,
            title, description, owner_principal_id, version_num, enabled,
            is_locked, allowed_surfaces, input_schema, output_schema, data,
            created_at, updated_at
        ) VALUES (
            v_rec.class_path, v_rec.parent_class_path, v_rec.node_id, 'cognitive_engine', v_rec.domain, v_rec.tier,
            v_rec.title, v_rec.description, v_rec.owner_principal_id, 1, v_rec.enabled,
            v_rec.is_locked, v_rec.allowed_surfaces, v_rec.input_schema, v_rec.output_schema, v_rec.data,
            EXTRACT(EPOCH FROM clock_timestamp()), EXTRACT(EPOCH FROM clock_timestamp())
        )
        ON CONFLICT (class_path) DO NOTHING;
        IF FOUND THEN
            v_seeded_engines_out := v_seeded_engines_out || jsonb_build_array(v_rec.class_path);
        ELSE
            v_kept_engines_out := v_kept_engines_out || jsonb_build_array(v_rec.class_path);
        END IF;
    END LOOP;

    -- Phase 2e: Seed-if-missing baseline cognitive profiles
    FOR v_rec IN SELECT * FROM _pkg_v2_incoming_profiles ORDER BY class_path ASC LOOP
        INSERT INTO public.catalog_nodes (
            class_path, parent_class_path, node_id, kind, domain, tier,
            title, description, owner_principal_id, version_num, enabled,
            is_locked, allowed_surfaces, input_schema, output_schema, data,
            created_at, updated_at
        ) VALUES (
            v_rec.class_path, v_rec.parent_class_path, v_rec.node_id, 'cognitive_profile', v_rec.domain, v_rec.tier,
            v_rec.title, v_rec.description, v_rec.owner_principal_id, 1, v_rec.enabled,
            v_rec.is_locked, v_rec.allowed_surfaces, v_rec.input_schema, v_rec.output_schema, v_rec.data,
            EXTRACT(EPOCH FROM clock_timestamp()), EXTRACT(EPOCH FROM clock_timestamp())
        )
        ON CONFLICT (class_path) DO NOTHING;
        IF FOUND THEN
            v_seeded_profiles_out := v_seeded_profiles_out || jsonb_build_array(v_rec.class_path);
        ELSE
            v_kept_profiles_out := v_kept_profiles_out || jsonb_build_array(v_rec.class_path);
        END IF;
    END LOOP;

    -- Phase 2f: Seed-if-missing baseline core_agent_protocol skill (never overwrite user customization)
    FOR v_rec IN SELECT * FROM _pkg_v2_incoming_seed_skills ORDER BY class_path ASC LOOP
        INSERT INTO public.catalog_nodes (
            class_path, parent_class_path, node_id, kind, domain, tier,
            title, description, owner_principal_id, version_num, enabled,
            is_locked, allowed_surfaces, input_schema, output_schema, data,
            created_at, updated_at
        ) VALUES (
            v_rec.class_path, v_rec.parent_class_path, v_rec.node_id, 'skill', v_rec.domain, v_rec.tier,
            v_rec.title, v_rec.description, v_rec.owner_principal_id, 1, v_rec.enabled,
            v_rec.is_locked, v_rec.allowed_surfaces, v_rec.input_schema, v_rec.output_schema, v_rec.data,
            EXTRACT(EPOCH FROM clock_timestamp()), EXTRACT(EPOCH FROM clock_timestamp())
        )
        ON CONFLICT (class_path) DO NOTHING;
        IF FOUND THEN
            v_seeded_skills_out := v_seeded_skills_out || jsonb_build_array(v_rec.class_path);
        ELSE
            v_kept_skills_out := v_kept_skills_out || jsonb_build_array(v_rec.class_path);
        END IF;
    END LOOP;

    -- Phase 2g: Seed-if-missing auth provider entities (preserve live operator tenant config)
    FOR v_rec IN SELECT * FROM _pkg_v2_incoming_auth_providers ORDER BY class_path ASC LOOP
        INSERT INTO public.catalog_nodes (
            class_path, parent_class_path, node_id, kind, domain, tier,
            title, description, owner_principal_id, version_num, enabled,
            is_locked, allowed_surfaces, input_schema, output_schema, data,
            created_at, updated_at
        ) VALUES (
            v_rec.class_path, v_rec.parent_class_path, v_rec.node_id, 'entity', v_rec.domain, v_rec.tier,
            v_rec.title, v_rec.description, v_rec.owner_principal_id, 1, v_rec.enabled,
            v_rec.is_locked, v_rec.allowed_surfaces, v_rec.input_schema, v_rec.output_schema, v_rec.data,
            EXTRACT(EPOCH FROM clock_timestamp()), EXTRACT(EPOCH FROM clock_timestamp())
        )
        ON CONFLICT (class_path) DO NOTHING;
        IF FOUND THEN
            v_seeded_auth_providers_out := v_seeded_auth_providers_out || jsonb_build_array(v_rec.class_path);
        ELSE
            v_kept_auth_providers_out := v_kept_auth_providers_out || jsonb_build_array(v_rec.class_path);
        END IF;
    END LOOP;

    -- Phase 3: Leaves-first scoped prune
    IF p_import_mode = 'sync_scoped' THEN
        FOR v_rec IN
            SELECT class_path, kind
            FROM _pkg_v2_prune_candidates
            WHERE status = 'prune'
            ORDER BY path_depth DESC, class_path DESC
        LOOP
            DELETE FROM public.catalog_nodes WHERE class_path = v_rec.class_path;
            v_pruned_out := v_pruned_out || jsonb_build_array(jsonb_build_object(
                'class_path', v_rec.class_path,
                'kind', v_rec.kind
            ));
        END LOOP;
    END IF;

    -- Phase 4: Replace unsealed single-domain pack UI assets atomically
    IF v_ui_asset_cnt > 0 THEN
        DELETE FROM public.pack_ui_assets
        WHERE pack_id = v_domains[1] AND NOT is_sealed;
        FOR v_ui_asset_rec IN SELECT key AS fn, (value #>> '{}') AS txt FROM jsonb_each(v_ui_assets_obj) ORDER BY key ASC LOOP
            v_ui_asset_ctype := CASE
                WHEN lower(v_ui_asset_rec.fn) LIKE '%.js' THEN 'application/javascript; charset=utf-8'
                WHEN lower(v_ui_asset_rec.fn) LIKE '%.css' THEN 'text/css; charset=utf-8'
                ELSE 'image/svg+xml'
            END;
            INSERT INTO public.pack_ui_assets (
                pack_id, filename, domain, content, content_type, sha512, sha256,
                byte_size, is_sealed, pack_version, updated_at
            ) VALUES (
                v_domains[1],
                v_ui_asset_rec.fn,
                v_domains[1],
                v_ui_asset_rec.txt,
                v_ui_asset_ctype,
                '',
                encode(sha256(convert_to(v_ui_asset_rec.txt, 'UTF8')), 'hex'),
                octet_length(convert_to(v_ui_asset_rec.txt, 'UTF8')),
                false,
                '',
                EXTRACT(EPOCH FROM clock_timestamp())
            );
        END LOOP;
    END IF;

    RETURN jsonb_build_object(
        'status', 'applied',
        'bundle_version', '2.0',
        'import_mode', p_import_mode,
        'scope_mode', v_scope_mode,
        'domains', to_jsonb(COALESCE(v_domains, '{}'::text[])),
        'counts', jsonb_build_object(
            'inserted', jsonb_array_length(v_inserted_out),
            'updated', jsonb_array_length(v_updated_out),
            'seeded_settings', jsonb_array_length(v_seeded_out),
            'kept_settings', jsonb_array_length(v_kept_out),
            'updated_setting_metadata', jsonb_array_length(v_updated_setting_metadata_out),
            'seeded_modes', jsonb_array_length(v_seeded_modes_out),
            'kept_modes', jsonb_array_length(v_kept_modes_out),
            'seeded_workpools', jsonb_array_length(v_seeded_workpools_out),
            'kept_workpools', jsonb_array_length(v_kept_workpools_out),
            'seeded_engines', jsonb_array_length(v_seeded_engines_out),
            'kept_engines', jsonb_array_length(v_kept_engines_out),
            'seeded_profiles', jsonb_array_length(v_seeded_profiles_out),
            'kept_profiles', jsonb_array_length(v_kept_profiles_out),
            'seeded_skills', jsonb_array_length(v_seeded_skills_out),
            'kept_skills', jsonb_array_length(v_kept_skills_out),
            'seeded_auth_providers', jsonb_array_length(v_seeded_auth_providers_out),
            'kept_auth_providers', jsonb_array_length(v_kept_auth_providers_out),
            'pruned', jsonb_array_length(v_pruned_out),
            'blocked_prunes', 0
        ) || CASE WHEN v_ui_asset_cnt > 0 THEN jsonb_build_object('ui_assets', v_ui_asset_cnt) ELSE '{}'::jsonb END,
        'inserted', v_inserted_out,
        'updated', v_updated_out,
        'seeded_settings', v_seeded_out,
        'kept_settings', v_kept_out,
        'updated_setting_metadata', v_updated_setting_metadata_out,
        'setting_metadata_warnings', v_setting_metadata_warnings,
        'seeded_modes', v_seeded_modes_out,
        'kept_modes', v_kept_modes_out,
        'seeded_workpools', v_seeded_workpools_out,
        'kept_workpools', v_kept_workpools_out,
        'seeded_engines', v_seeded_engines_out,
        'kept_engines', v_kept_engines_out,
        'seeded_profiles', v_seeded_profiles_out,
        'kept_profiles', v_kept_profiles_out,
        'seeded_skills', v_seeded_skills_out,
        'kept_skills', v_kept_skills_out,
        'seeded_auth_providers', v_seeded_auth_providers_out,
        'kept_auth_providers', v_kept_auth_providers_out,
        'pruned', v_pruned_out,
        'blocked_prunes', '[]'::jsonb
    ) || CASE WHEN v_ui_asset_cnt > 0 THEN jsonb_build_object('ui_assets_upserted', v_ui_asset_names) ELSE '{}'::jsonb END;
END;
$_$;


--
-- Name: fn_package_import_sealed_pack(jsonb, jsonb, double precision, jsonb); Type: FUNCTION; Schema: public; Owner: -
--

DROP FUNCTION IF EXISTS public.fn_package_import_sealed_pack(jsonb, jsonb, double precision);
CREATE OR REPLACE FUNCTION public.fn_package_import_sealed_pack(p_pack_manifest jsonb, p_nodes jsonb, p_installed_at double precision, p_ui_assets jsonb DEFAULT '{}'::jsonb) RETURNS jsonb
    LANGUAGE plpgsql
    AS $_$
DECLARE
    v_pack_id text := btrim(COALESCE(p_pack_manifest->>'pack_id', ''));
    v_publisher_id text := btrim(COALESCE(p_pack_manifest->>'publisher_id', ''));
    v_key_id text := btrim(COALESCE(p_pack_manifest->>'key_id', ''));
    v_pack_version text := btrim(COALESCE(p_pack_manifest->>'pack_version', ''));
    v_pack_seq bigint := (p_pack_manifest->>'pack_seq')::bigint;
    v_manifest_digest text := btrim(COALESCE(p_pack_manifest->>'manifest_digest', ''));
    v_manifest_sig text := btrim(COALESCE(p_pack_manifest->>'signature_b64', ''));
    v_ext_hooks jsonb := COALESCE(p_pack_manifest->'extension_hooks', '[]'::jsonb);
    v_inst_root text;
    v_prior_list jsonb := '[]'::jsonb;
    v_prev_pub text;
    v_prev_seq bigint;
    v_has_to boolean := (p_pack_manifest ? 'allow_downgrade_to_seq') AND (p_pack_manifest->'allow_downgrade_to_seq' <> 'null'::jsonb);
    v_has_from boolean := (p_pack_manifest ? 'allow_downgrade_from_seq') AND (p_pack_manifest->'allow_downgrade_from_seq' <> 'null'::jsonb);
    v_has_exp boolean := (p_pack_manifest ? 'allow_downgrade_expires_at') AND (p_pack_manifest->'allow_downgrade_expires_at' <> 'null'::jsonb);
    v_allow_to bigint;
    v_allow_from bigint;
    v_allow_exp_raw text;
    v_allow_exp timestamptz;
    v_core_domains text[] := ARRAY['identity', 'system', 'cognition', 'room', 'workflow', 'http', 'database', 'ekv', 'hypervisor', 'inference'];
    v_root_dom text;
    v_parent_root text;
    v_incoming_cps text[] := '{}'::text[];
    v_rec record;
    v_parent text;
    v_surfs text[];
    v_holder_cp text;
    v_upserted jsonb := '[]'::jsonb;
    v_pruned jsonb := '[]'::jsonb;
    v_node_list jsonb;
    v_ui_assets_obj jsonb := COALESCE(p_ui_assets, '{}'::jsonb);
    v_ui_asset_keys text[] := '{}'::text[];
    v_ui_asset_list jsonb := '[]'::jsonb;
    v_ui_asset_cnt int := 0;
    v_ui_asset_rec record;
    v_ui_asset_txt text;
    v_ui_asset_ctype text;
    v_ui_asset_sha512 text;
    v_ui_asset_sha256 text;
    v_ui_asset_bytes int;
    v_ui_asset_expected_sha512 text;
    v_ui_asset_total bigint := 0;
    v_manifest_asset_digests jsonb := COALESCE(p_pack_manifest->'asset_digests', '{}'::jsonb);
    v_pack_domain text := split_part(v_pack_id, '.', 1);
BEGIN
    IF v_pack_id = '' OR v_publisher_id = '' OR v_key_id = '' OR v_pack_version = '' OR v_pack_seq IS NULL OR v_pack_seq <= 0 OR v_manifest_digest = '' OR v_manifest_sig = '' THEN
        RAISE EXCEPTION '[1005] Invalid verified pack manifest passed to fn_package_import_sealed_pack.';
    END IF;
    IF p_nodes IS NULL OR jsonb_typeof(p_nodes) <> 'array' OR jsonb_array_length(p_nodes) = 0 THEN
        RAISE EXCEPTION '[1005] Sealed pack requires non-empty node array.';
    END IF;
    IF (v_has_to OR v_has_from OR v_has_exp) AND NOT (v_has_to AND v_has_from AND v_has_exp) THEN
        RAISE EXCEPTION '[1005] Partial rollback authorization on pack %; must provide allow_downgrade_to_seq, allow_downgrade_from_seq, and allow_downgrade_expires_at.', v_pack_id;
    END IF;

    SELECT class_path INTO v_inst_root
    FROM public.catalog_nodes
    WHERE kind = 'instance'
    LIMIT 1;
    IF v_inst_root IS NULL THEN
        RAISE EXCEPTION 'catalog_nodes instance root is missing.';
    END IF;

    SELECT COALESCE(node_list, '[]'::jsonb), publisher_id, pack_seq
    INTO v_prior_list, v_prev_pub, v_prev_seq
    FROM public.pack_installs
    WHERE pack_id = v_pack_id
    FOR UPDATE;
    IF FOUND THEN
        IF btrim(COALESCE(v_prev_pub, '')) <> '' AND btrim(v_prev_pub) <> v_publisher_id THEN
            RAISE EXCEPTION '[1005] Publisher mismatch for pack %: installed by %, attempted %.', v_pack_id, v_prev_pub, v_publisher_id;
        END IF;
        IF v_pack_seq <= COALESCE(v_prev_seq, 0) THEN
            IF NOT (v_has_to AND v_has_from AND v_has_exp) THEN
                RAISE EXCEPTION '[1005] Anti-downgrade/replay rejection for pack %: incoming pack_seq % <= installed pack_seq %.', v_pack_id, v_pack_seq, COALESCE(v_prev_seq, 0);
            END IF;
            IF jsonb_typeof(p_pack_manifest->'allow_downgrade_to_seq') <> 'number'
               OR jsonb_typeof(p_pack_manifest->'allow_downgrade_from_seq') <> 'number'
               OR jsonb_typeof(p_pack_manifest->'allow_downgrade_expires_at') <> 'string'
               OR btrim(p_pack_manifest->>'allow_downgrade_to_seq') !~ '^[0-9]+$'
               OR btrim(p_pack_manifest->>'allow_downgrade_from_seq') !~ '^[0-9]+$' THEN
                RAISE EXCEPTION '[1005] Malformed rollback authorization fields for pack %.', v_pack_id;
            END IF;
            v_allow_to := btrim(p_pack_manifest->>'allow_downgrade_to_seq')::bigint;
            v_allow_from := btrim(p_pack_manifest->>'allow_downgrade_from_seq')::bigint;
            v_allow_exp_raw := btrim(COALESCE(p_pack_manifest->>'allow_downgrade_expires_at', ''));
            IF v_allow_to <> v_pack_seq OR v_allow_from <> v_prev_seq OR v_allow_exp_raw = '' THEN
                RAISE EXCEPTION '[1005] Rollback sequence mismatch for pack % (to=% vs %, from=% vs %).', v_pack_id, v_allow_to, v_pack_seq, v_allow_from, v_prev_seq;
            END IF;
            BEGIN
                v_allow_exp := v_allow_exp_raw::timestamptz;
            EXCEPTION WHEN OTHERS THEN
                RAISE EXCEPTION '[1005] Invalid rollback expiration timestamp for pack %.', v_pack_id;
            END;
            IF v_allow_exp <= clock_timestamp() THEN
                RAISE EXCEPTION '[1005] Expired rollback authorization for pack % (expired at %).', v_pack_id, v_allow_exp;
            END IF;
        END IF;
    ELSE
        v_prior_list := '[]'::jsonb;
    END IF;

    SELECT COALESCE(array_agg(btrim(elem->>'class_path')), '{}'::text[])
    INTO v_incoming_cps
    FROM jsonb_array_elements(p_nodes) AS elem;

    -- Rename any node_id holder that is about to be pruned out of this same pack to avoid node_id UNIQUE conflict
    FOR v_rec IN
        SELECT
            btrim(elem->>'class_path') AS cp,
            btrim(elem->>'node_id') AS nid
        FROM jsonb_array_elements(p_nodes) AS elem
    LOOP
        SELECT cn.class_path INTO v_holder_cp
        FROM public.catalog_nodes cn
        WHERE cn.node_id = v_rec.nid
          AND cn.class_path <> v_rec.cp
          AND v_prior_list ? cn.class_path
          AND NOT (cn.class_path = ANY(v_incoming_cps))
        LIMIT 1;
        IF v_holder_cp IS NOT NULL THEN
            UPDATE public.catalog_nodes
            SET node_id = node_id || '__pruning_' || substr(md5(class_path), 1, 8)
            WHERE class_path = v_holder_cp;
        END IF;
    END LOOP;

    -- Parents-first atomic upsert
    FOR v_rec IN
        SELECT
            btrim(elem->>'class_path') AS cp,
            NULLIF(btrim(COALESCE(elem->>'parent_class_path', '')), '') AS raw_parent,
            btrim(COALESCE(elem->>'node_id', '')) AS nid,
            btrim(COALESCE(elem->>'kind', '')) AS knd,
            btrim(COALESCE(elem->>'domain', '')) AS dom,
            btrim(COALESCE(elem->>'tier', '')) AS tr,
            COALESCE(elem->>'title', '') AS ttl,
            COALESCE(elem->>'description', '') AS dsc,
            btrim(COALESCE(elem->>'owner_principal_id', 'system')) AS owner_pid,
            COALESCE((elem->>'enabled')::boolean, true) AS en,
            COALESCE(elem->'allowed_surfaces', '[]'::jsonb) AS raw_surfs,
            COALESCE(elem->'input_schema', '{}'::jsonb) AS in_sch,
            COALESCE(elem->'output_schema', '{}'::jsonb) AS out_sch,
            COALESCE(elem->'data', '{}'::jsonb) AS d_json,
            elem->'pack_seal' AS p_seal,
            COALESCE(array_length(string_to_array(btrim(elem->>'class_path'), '.'), 1), 1) AS path_depth,
            CASE btrim(COALESCE(elem->>'kind', ''))
                WHEN 'domain' THEN 1
                WHEN 'class' THEN 2
                WHEN 'substrate' THEN 3
                WHEN 'surface' THEN 4
                WHEN 'portal' THEN 5
                WHEN 'worker' THEN 6
                WHEN 'report' THEN 8
                ELSE 7
            END AS kind_rank
        FROM jsonb_array_elements(p_nodes) AS elem
        ORDER BY kind_rank ASC, path_depth ASC, cp ASC
    LOOP
        IF v_rec.cp = '' OR v_rec.knd = '' OR v_rec.knd = 'instance' THEN
            RAISE EXCEPTION '[1003] Forbidden or malformed sealed node kind/class_path (%/ %).', v_rec.knd, v_rec.cp;
        END IF;
        IF v_rec.cp = 'identity.user' OR v_rec.cp LIKE 'identity.user.%' THEN
            RAISE EXCEPTION '[1003] Refusing to write customer namespace % from pack import.', v_rec.cp;
        END IF;
        v_root_dom := split_part(v_rec.cp, '.', 1);
        IF v_rec.dom = '' OR v_rec.dom <> v_root_dom THEN
            RAISE EXCEPTION '[1003] Sealed node % domain % does not match root domain %.', v_rec.cp, v_rec.dom, v_root_dom;
        END IF;
        IF v_root_dom = ANY(v_core_domains) OR v_rec.dom = ANY(v_core_domains) THEN
            RAISE EXCEPTION '[1003] Core FlockV domain node % cannot be imported via sealed pack.', v_rec.cp;
        END IF;
        IF v_rec.p_seal IS NULL OR jsonb_typeof(v_rec.p_seal) <> 'object'
           OR btrim(COALESCE(v_rec.p_seal->>'pack_id', '')) <> v_pack_id
           OR btrim(COALESCE(v_rec.p_seal->>'publisher_id', '')) <> v_publisher_id
           OR btrim(COALESCE(v_rec.p_seal->>'manifest_digest', '')) <> v_manifest_digest THEN
            RAISE EXCEPTION '[1005] Missing or mismatched pack_seal metadata on node %.', v_rec.cp;
        END IF;

        IF v_rec.knd = 'domain' THEN
            IF position('.' in v_rec.cp) > 0 THEN
                RAISE EXCEPTION '[1003] Domain node % must not contain dots in class_path.', v_rec.cp;
            END IF;
            IF v_rec.raw_parent IS NOT NULL AND v_rec.raw_parent <> '$INSTANCE' AND v_rec.raw_parent <> v_inst_root THEN
                RAISE EXCEPTION '[1003] Domain node % has invalid parent_class_path %.', v_rec.cp, v_rec.raw_parent;
            END IF;
            v_parent := v_inst_root;
        ELSE
            IF v_rec.raw_parent IS NULL OR v_rec.raw_parent = '$INSTANCE' OR v_rec.raw_parent = v_inst_root
               OR v_rec.raw_parent = 'identity.user' OR v_rec.raw_parent LIKE 'identity.user.%' THEN
                RAISE EXCEPTION '[1003] Sealed node % has forbidden parent_class_path %.', v_rec.cp, COALESCE(v_rec.raw_parent, '<null>');
            END IF;
            v_parent_root := split_part(v_rec.raw_parent, '.', 1);
            IF v_parent_root <> v_root_dom OR v_parent_root = ANY(v_core_domains) THEN
                RAISE EXCEPTION '[1003] Sealed node % parent_class_path % crosses out of domain %.', v_rec.cp, v_rec.raw_parent, v_root_dom;
            END IF;
            v_parent := v_rec.raw_parent;
        END IF;

        IF v_rec.knd = 'workflow' THEN
            SELECT COALESCE(array_agg(s), '{}'::text[]) INTO v_surfs
            FROM jsonb_array_elements_text(v_rec.raw_surfs) AS s;
        ELSE
            v_surfs := '{}'::text[];
        END IF;

        IF v_rec.knd = 'setting' THEN
            IF EXISTS (
                SELECT 1
                FROM public.catalog_nodes cn
                WHERE cn.class_path = v_rec.cp
                  AND cn.pack_seal IS NOT NULL
                  AND COALESCE(cn.pack_seal->>'pack_id', '') <> v_pack_id
            ) THEN
                RAISE EXCEPTION '[1005] Sealed node % belongs to another pack; refusing overwrite.', v_rec.cp;
            END IF;

            INSERT INTO public.catalog_nodes (
                class_path, parent_class_path, node_id, kind, domain, tier,
                title, description, owner_principal_id, version_num, enabled, is_locked,
                allowed_surfaces, input_schema, output_schema, data, pack_seal,
                created_at, updated_at
            ) VALUES (
                v_rec.cp, v_parent, v_rec.nid, v_rec.knd, v_rec.dom, v_rec.tr,
                v_rec.ttl, v_rec.dsc, v_rec.owner_pid, 1, v_rec.en, false,
                v_surfs, v_rec.in_sch, v_rec.out_sch, v_rec.d_json, NULL,
                EXTRACT(EPOCH FROM clock_timestamp()), EXTRACT(EPOCH FROM clock_timestamp())
            )
            ON CONFLICT (class_path) DO NOTHING;
        ELSE
            INSERT INTO public.catalog_nodes (
                class_path, parent_class_path, node_id, kind, domain, tier,
                title, description, owner_principal_id, version_num, enabled, is_locked,
                allowed_surfaces, input_schema, output_schema, data, pack_seal,
                created_at, updated_at
            ) VALUES (
                v_rec.cp, v_parent, v_rec.nid, v_rec.knd, v_rec.dom, v_rec.tr,
                v_rec.ttl, v_rec.dsc, v_rec.owner_pid, 1, v_rec.en, true,
                v_surfs, v_rec.in_sch, v_rec.out_sch, v_rec.d_json, v_rec.p_seal,
                EXTRACT(EPOCH FROM clock_timestamp()), EXTRACT(EPOCH FROM clock_timestamp())
            )
            ON CONFLICT (class_path) DO UPDATE SET
                parent_class_path = EXCLUDED.parent_class_path,
                node_id = EXCLUDED.node_id,
                kind = EXCLUDED.kind,
                domain = EXCLUDED.domain,
                tier = EXCLUDED.tier,
                title = EXCLUDED.title,
                description = EXCLUDED.description,
                owner_principal_id = EXCLUDED.owner_principal_id,
                is_locked = true,
                allowed_surfaces = EXCLUDED.allowed_surfaces,
                input_schema = EXCLUDED.input_schema,
                output_schema = EXCLUDED.output_schema,
                data = EXCLUDED.data,
                pack_seal = EXCLUDED.pack_seal,
                updated_at = EXTRACT(EPOCH FROM clock_timestamp())
            WHERE (
                public.catalog_nodes.pack_seal IS NULL
                OR COALESCE(public.catalog_nodes.pack_seal->>'pack_id', '') = v_pack_id
            );

            IF NOT FOUND THEN
                RAISE EXCEPTION '[1005] Sealed node % belongs to another pack; refusing overwrite.', v_rec.cp;
            END IF;
        END IF;

        v_upserted := v_upserted || jsonb_build_array(jsonb_build_object(
            'class_path', v_rec.cp,
            'kind', v_rec.knd,
            'domain', v_rec.dom
        ));
    END LOOP;

    -- Leaves-first prune of nodes removed between prior pack revision and incoming manifest
    FOR v_rec IN
        SELECT elem #>> '{}' AS cp
        FROM jsonb_array_elements(v_prior_list) AS elem
        WHERE (elem #>> '{}') <> 'identity.user'
          AND (elem #>> '{}') NOT LIKE 'identity.user.%'
          AND NOT ((elem #>> '{}') = ANY(v_incoming_cps))
        ORDER BY COALESCE(array_length(string_to_array(elem #>> '{}', '.'), 1), 1) DESC, (elem #>> '{}') DESC
    LOOP
        DELETE FROM public.catalog_nodes
        WHERE class_path = v_rec.cp
          AND (pack_seal IS NULL OR pack_seal->>'pack_id' = v_pack_id);
        IF FOUND THEN
            v_pruned := v_pruned || jsonb_build_array(jsonb_build_object('class_path', v_rec.cp));
        END IF;
    END LOOP;

    SELECT COALESCE(jsonb_agg(x ORDER BY x ASC), '[]'::jsonb)
    INTO v_node_list
    FROM unnest(v_incoming_cps) AS x;

    INSERT INTO public.pack_installs (
        pack_id, publisher_id, key_id, pack_version, pack_seq,
        manifest_digest, manifest_sig, manifest_json, node_list,
        extension_hooks, installed_at
    ) VALUES (
        v_pack_id, v_publisher_id, v_key_id, v_pack_version, v_pack_seq,
        v_manifest_digest, v_manifest_sig, p_pack_manifest, v_node_list,
        v_ext_hooks, COALESCE(p_installed_at, EXTRACT(EPOCH FROM clock_timestamp()))
    )
    ON CONFLICT (pack_id) DO UPDATE SET
        publisher_id = EXCLUDED.publisher_id,
        key_id = EXCLUDED.key_id,
        pack_version = EXCLUDED.pack_version,
        pack_seq = EXCLUDED.pack_seq,
        manifest_digest = EXCLUDED.manifest_digest,
        manifest_sig = EXCLUDED.manifest_sig,
        manifest_json = EXCLUDED.manifest_json,
        node_list = EXCLUDED.node_list,
        extension_hooks = EXCLUDED.extension_hooks,
        installed_at = EXCLUDED.installed_at;

    -- Persist verified UI assets atomically inside the same sealed install transaction
    IF jsonb_typeof(v_ui_assets_obj) <> 'object' THEN
        RAISE EXCEPTION '[1005] Invalid p_ui_assets passed to fn_package_import_sealed_pack.';
    END IF;
    IF p_pack_manifest ? 'asset_digests' AND jsonb_typeof(p_pack_manifest->'asset_digests') <> 'object' THEN
        RAISE EXCEPTION '[1005] Invalid asset_digests in pack manifest.';
    END IF;
    IF (SELECT COUNT(*) FROM jsonb_object_keys(v_ui_assets_obj)) > 25 THEN
        RAISE EXCEPTION '[1005] Sealed pack ui_assets exceeds max file count (25).';
    END IF;

    SELECT COALESCE(array_agg(k ORDER BY k ASC), '{}'::text[])
    INTO v_ui_asset_keys
    FROM jsonb_object_keys(v_ui_assets_obj) AS k;

    IF COALESCE(array_length(v_ui_asset_keys, 1), 0) > 0 THEN
        IF v_pack_domain = ANY(v_core_domains) THEN
            RAISE EXCEPTION '[1003] Core domain pack_id "%" cannot persist sealed UI assets.', v_pack_id;
        END IF;
        DELETE FROM public.pack_ui_assets
        WHERE pack_id = v_pack_id
          AND NOT (filename = ANY(v_ui_asset_keys));
    ELSE
        DELETE FROM public.pack_ui_assets
        WHERE pack_id = v_pack_id;
    END IF;

    FOR v_ui_asset_rec IN SELECT key AS fn, value AS val FROM jsonb_each(v_ui_assets_obj) ORDER BY key ASC LOOP
        IF v_ui_asset_rec.fn !~ '^[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.(js|css|svg)$' OR position('..' in v_ui_asset_rec.fn) > 0 THEN
            RAISE EXCEPTION '[1005] Invalid sealed UI asset filename "%".', v_ui_asset_rec.fn;
        END IF;
        IF jsonb_typeof(v_ui_asset_rec.val) = 'object' THEN
            v_ui_asset_txt := COALESCE(v_ui_asset_rec.val->>'content', '');
            v_ui_asset_sha512 := btrim(COALESCE(v_ui_asset_rec.val->>'sha512', ''));
        ELSIF jsonb_typeof(v_ui_asset_rec.val) = 'string' THEN
            v_ui_asset_txt := v_ui_asset_rec.val #>> '{}';
            v_ui_asset_sha512 := btrim(COALESCE(v_manifest_asset_digests->>v_ui_asset_rec.fn, ''));
        ELSE
            RAISE EXCEPTION '[1005] Invalid sealed UI asset entry for "%".', v_ui_asset_rec.fn;
        END IF;
        v_ui_asset_expected_sha512 := btrim(COALESCE(v_manifest_asset_digests->>v_ui_asset_rec.fn, ''));
        IF v_ui_asset_expected_sha512 = '' OR v_ui_asset_sha512 <> v_ui_asset_expected_sha512 THEN
            RAISE EXCEPTION '[1005] Sealed UI asset digest missing or mismatched for "%".', v_ui_asset_rec.fn;
        END IF;
        v_ui_asset_bytes := octet_length(convert_to(v_ui_asset_txt, 'UTF8'));
        IF v_ui_asset_bytes > 524288 THEN
            RAISE EXCEPTION '[1005] Sealed UI asset "%" exceeds max size (512 KB).', v_ui_asset_rec.fn;
        END IF;
        v_ui_asset_total := v_ui_asset_total + v_ui_asset_bytes;
        IF v_ui_asset_total > 2097152 THEN
            RAISE EXCEPTION '[1005] Sealed pack ui_assets exceeds total limit (2 MB).';
        END IF;
        v_ui_asset_sha256 := encode(sha256(convert_to(v_ui_asset_txt, 'UTF8')), 'hex');
        IF jsonb_typeof(v_ui_asset_rec.val) = 'object' AND COALESCE(v_ui_asset_rec.val->>'sha256', '') <> '' AND (v_ui_asset_rec.val->>'sha256') <> v_ui_asset_sha256 THEN
            RAISE EXCEPTION '[1005] Sealed UI asset SHA-256 mismatch for "%".', v_ui_asset_rec.fn;
        END IF;
        v_ui_asset_ctype := CASE
            WHEN lower(v_ui_asset_rec.fn) LIKE '%.js' THEN 'application/javascript; charset=utf-8'
            WHEN lower(v_ui_asset_rec.fn) LIKE '%.css' THEN 'text/css; charset=utf-8'
            ELSE 'image/svg+xml'
        END;
        INSERT INTO public.pack_ui_assets (
            pack_id, filename, domain, content, content_type, sha512, sha256,
            byte_size, is_sealed, pack_version, updated_at
        ) VALUES (
            v_pack_id, v_ui_asset_rec.fn, v_pack_domain, v_ui_asset_txt, v_ui_asset_ctype,
            v_ui_asset_sha512, v_ui_asset_sha256, v_ui_asset_bytes, true, v_pack_version,
            COALESCE(p_installed_at, EXTRACT(EPOCH FROM clock_timestamp()))
        )
        ON CONFLICT (pack_id, filename) DO UPDATE SET
            domain = EXCLUDED.domain,
            content = EXCLUDED.content,
            content_type = EXCLUDED.content_type,
            sha512 = EXCLUDED.sha512,
            sha256 = EXCLUDED.sha256,
            byte_size = EXCLUDED.byte_size,
            is_sealed = true,
            pack_version = EXCLUDED.pack_version,
            updated_at = EXCLUDED.updated_at;
        v_ui_asset_cnt := v_ui_asset_cnt + 1;
        v_ui_asset_list := v_ui_asset_list || jsonb_build_array(v_ui_asset_rec.fn);
    END LOOP;

    IF (SELECT COUNT(*) FROM jsonb_object_keys(v_manifest_asset_digests)) <> v_ui_asset_cnt THEN
        RAISE EXCEPTION '[1005] Sealed pack "%" ui_assets count (%) does not match manifest asset_digests.', v_pack_id, v_ui_asset_cnt;
    END IF;

    RETURN jsonb_build_object(
        'status', 'applied',
        'sealed_pack', true,
        'pack_id', v_pack_id,
        'publisher_id', v_publisher_id,
        'key_id', v_key_id,
        'pack_version', v_pack_version,
        'pack_seq', v_pack_seq,
        'manifest_digest', v_manifest_digest,
        'counts', jsonb_build_object(
            'upserted', jsonb_array_length(v_upserted),
            'pruned', jsonb_array_length(v_pruned),
            'blocked_prunes', 0,
            'ui_assets', v_ui_asset_cnt
        ),
        'ui_assets_list', v_ui_asset_list,
        'upserted', v_upserted,
        'pruned', v_pruned
    );
END;
$_$;


--
-- Name: fn_package_uninstall_domain(text, boolean, text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_package_uninstall_domain(p_domain text, p_purge_data_records boolean, p_actor text) RETURNS jsonb
    LANGUAGE plpgsql
    AS $_$
DECLARE
    v_dom text := lower(btrim(COALESCE(p_domain, '')));
    v_actor text := COALESCE(NULLIF(btrim(COALESCE(p_actor, '')), ''), 'system');
    v_core_domains constant text[] := ARRAY[
        'cognition','database','docs','ekv','http','hypervisor','identity',
        'inference','room','sdlc','system','tracker','web','workflow'
    ]::text[];
    v_cps text[] := ARRAY[]::text[];
    v_sealed_cnt integer := 0;
    v_ext_deps text[] := ARRAY[]::text[];
    v_rec_count bigint := 0;
    v_rec_classes text[] := ARRAY[]::text[];
    v_workers text[] := ARRAY[]::text[];
    v_removed_records bigint := 0;
    v_removed_nodes integer := 0;
    v_removed_ui_assets integer := 0;
    v_prev_hash text := '';
    v_entry_id text;
    v_ts double precision := EXTRACT(EPOCH FROM clock_timestamp());
    v_payload jsonb;
    v_hash text;
    v_workers_notice text := '';
    v_disk_notice text := '';
BEGIN
    IF v_dom = '' OR v_dom !~ '^[a-z][a-z0-9_]{1,47}$' THEN
        RAISE EXCEPTION '[1004] Invalid domain slug ''%'': must match ^[a-z][a-z0-9_]{1,47}$.', v_dom;
    END IF;

    PERFORM pg_advisory_xact_lock(hashtext('uninstall_domain:' || v_dom));

    IF v_dom = ANY(v_core_domains) THEN
        RAISE EXCEPTION '[1005] Domain ''%'' is one of the 14 Core domains and cannot be uninstalled.', v_dom;
    END IF;

    SELECT COALESCE(array_agg(cn.class_path ORDER BY cn.class_path), ARRAY[]::text[])
    INTO v_cps
    FROM public.catalog_nodes cn
    WHERE cn.domain = v_dom;

    IF COALESCE(array_length(v_cps, 1), 0) = 0 THEN
        RAISE EXCEPTION '[1004] Domain ''%'' has no installed catalog nodes.', v_dom;
    END IF;

    SELECT COUNT(*)::int
    INTO v_sealed_cnt
    FROM public.catalog_nodes cn
    WHERE cn.domain = v_dom
      AND (
          cn.pack_seal IS NOT NULL
          OR EXISTS (
              SELECT 1 FROM public.pack_installs pi
              WHERE jsonb_exists(pi.node_list, cn.class_path)
          )
      );

    IF v_sealed_cnt > 0 THEN
        RAISE EXCEPTION '[1005] Domain ''%'' owns % sealed pack node(s); use system.package.uninstall_pack instead.', v_dom, v_sealed_cnt;
    END IF;

    SELECT COALESCE(array_agg(sub.class_path), ARRAY[]::text[])
    INTO v_ext_deps
    FROM (
        SELECT cn.class_path
        FROM public.catalog_nodes cn
        WHERE cn.domain <> v_dom
          AND cn.parent_class_path = ANY(v_cps)
        ORDER BY cn.class_path
        LIMIT 5
    ) sub;

    IF COALESCE(array_length(v_ext_deps, 1), 0) > 0 THEN
        RAISE EXCEPTION '[1005] Domain ''%'' cannot be uninstalled because external nodes depend on it: [%].', v_dom, array_to_string(v_ext_deps, ', ');
    END IF;

    SELECT
        COUNT(*)::bigint,
        COALESCE(array_agg(DISTINCT dr.class_path ORDER BY dr.class_path), ARRAY[]::text[])
    INTO v_rec_count, v_rec_classes
    FROM public.data_records dr
    WHERE dr.domain = v_dom OR dr.class_path = ANY(v_cps);

    IF v_rec_count > 0 AND NOT COALESCE(p_purge_data_records, false) THEN
        RAISE EXCEPTION '[1005] Domain ''%'' still has % saved data_records across [%]. Export/back up first or pass purge_data_records=true to delete both nodes and records.',
            v_dom, v_rec_count, array_to_string(v_rec_classes, ', ');
    END IF;

    SELECT COALESCE(array_agg(cn.class_path ORDER BY cn.class_path), ARRAY[]::text[])
    INTO v_workers
    FROM public.catalog_nodes cn
    WHERE cn.domain = v_dom AND cn.kind = 'worker';

    IF COALESCE(p_purge_data_records, false) THEN
        DELETE FROM public.data_records dr
        WHERE dr.domain = v_dom OR dr.class_path = ANY(v_cps);
        GET DIAGNOSTICS v_removed_records = ROW_COUNT;
    END IF;

    DELETE FROM public.catalog_edges ce
    WHERE ce.target_class_path = ANY(v_cps)
      AND NOT public.fn_is_sealed_node(ce.source_class_path);

    DELETE FROM public.pack_ui_assets
    WHERE (domain = v_dom OR pack_id = v_dom) AND NOT is_sealed;
    GET DIAGNOSTICS v_removed_ui_assets = ROW_COUNT;

    DELETE FROM public.catalog_nodes cn
    WHERE cn.domain = v_dom
      AND cn.pack_seal IS NULL;
    GET DIAGNOSTICS v_removed_nodes = ROW_COUNT;

    SELECT COALESCE(al.entry_hash, '')
    INTO v_prev_hash
    FROM public.audit_ledger al
    ORDER BY al.timestamp DESC, al.entry_id DESC
    LIMIT 1;

    v_entry_id := 'aud_dom_' || replace(uuid_generate_v4()::text, '-', '');
    v_payload := jsonb_build_object(
        'domain', v_dom,
        'removed_nodes', v_removed_nodes,
        'removed_data_records', v_removed_records,
        'removed_ui_assets', v_removed_ui_assets,
        'purge_data_records', COALESCE(p_purge_data_records, false),
        'running_workers', to_jsonb(v_workers)
    );
    v_hash := encode(
        sha256(convert_to(v_entry_id || '|' || v_actor || '|PACK_DOMAIN_UNINSTALLED|' || v_dom || '|' || v_payload::text || '|' || btrim(COALESCE(v_prev_hash, '')), 'UTF8')),
        'hex'
    );
    INSERT INTO public.audit_ledger (entry_id, timestamp, actor_principal_id, action, resource, payload, prev_hash, entry_hash)
    VALUES (
        v_entry_id,
        v_ts,
        v_actor,
        'PACK_DOMAIN_UNINSTALLED',
        v_dom,
        v_payload,
        CASE WHEN btrim(COALESCE(v_prev_hash, '')) <> '' THEN rpad(substr(btrim(v_prev_hash), 1, 64), 64, '0') ELSE NULL END,
        rpad(substr(v_hash, 1, 64), 64, '0')
    );

    IF COALESCE(array_length(v_workers, 1), 0) > 0 THEN
        v_workers_notice := 'Removed worker definitions (' || array_to_string(v_workers, ', ') || '). Any already-running containers for these workers must be stopped manually in Containers & Hosts or via CLI.';
    END IF;
    v_disk_notice := 'Host files on disk (e.g. domains/' || v_dom || '/ or packs/' || v_dom || '/) are never deleted by database uninstall.';

    RETURN jsonb_build_object(
        'status', 'uninstalled',
        'domain', v_dom,
        'removed_nodes', v_removed_nodes,
        'removed_data_records', v_removed_records,
        'removed_ui_assets', v_removed_ui_assets,
        'running_workers', to_jsonb(v_workers),
        'running_workers_notice', v_workers_notice,
        'disk_files_notice', v_disk_notice
    );
END;
$_$;


--
-- Name: fn_package_uninstall_pack(text, text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_package_uninstall_pack(p_pack_id text, p_actor text) RETURNS jsonb
    LANGUAGE plpgsql
    AS $$
DECLARE
    v_pack_id text := btrim(COALESCE(p_pack_id, ''));
    v_actor text := COALESCE(NULLIF(btrim(p_actor), ''), 'system');
    v_row public.pack_installs%ROWTYPE;
    v_rec record;
    v_deleted jsonb := '[]'::jsonb;
    v_deleted_records integer := 0;
    v_deleted_ui_assets integer := 0;
    v_deleted_licenses integer := 0;
    v_row_rc integer := 0;
    v_prev_hash text := '';
    v_entry_id text;
    v_ts double precision := EXTRACT(EPOCH FROM clock_timestamp());
    v_payload jsonb;
    v_hash text;
BEGIN
    IF v_pack_id = '' THEN
        RAISE EXCEPTION '[1004] pack_id is required to uninstall a sealed pack.';
    END IF;

    SELECT * INTO v_row
    FROM public.pack_installs
    WHERE pack_id = v_pack_id
    FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION '[1004] Sealed pack "%" is not installed.', v_pack_id;
    END IF;

    FOR v_rec IN
        SELECT cp
        FROM (
            SELECT elem #>> '{}' AS cp FROM jsonb_array_elements(COALESCE(v_row.node_list, '[]'::jsonb)) AS elem
            UNION
            SELECT class_path AS cp FROM public.catalog_nodes WHERE pack_seal->>'pack_id' = v_pack_id
        ) all_targets
        WHERE cp IS NOT NULL
          AND btrim(cp) <> ''
          AND cp <> 'identity.user'
          AND cp NOT LIKE 'identity.user.%'
        ORDER BY COALESCE(array_length(string_to_array(cp, '.'), 1), 1) DESC, cp DESC
    LOOP
        DELETE FROM public.data_records
        WHERE class_path = v_rec.cp
          AND class_path <> 'identity.user'
          AND class_path NOT LIKE 'identity.user.%';
        GET DIAGNOSTICS v_row_rc = ROW_COUNT;
        v_deleted_records := v_deleted_records + v_row_rc;

        DELETE FROM public.catalog_nodes
        WHERE class_path = v_rec.cp
          AND class_path <> 'identity.user'
          AND class_path NOT LIKE 'identity.user.%';
        IF FOUND THEN
            v_deleted := v_deleted || jsonb_build_array(v_rec.cp);
        END IF;
    END LOOP;

    DELETE FROM public.pack_ui_assets WHERE pack_id = v_pack_id;
    GET DIAGNOSTICS v_deleted_ui_assets = ROW_COUNT;

    DELETE FROM public.pack_licenses WHERE pack_id = v_pack_id;
    GET DIAGNOSTICS v_deleted_licenses = ROW_COUNT;

    DELETE FROM public.pack_installs WHERE pack_id = v_pack_id;

    SELECT COALESCE(entry_hash, '') INTO v_prev_hash
    FROM public.audit_ledger
    ORDER BY timestamp DESC, entry_id DESC
    LIMIT 1;
    IF v_prev_hash IS NULL THEN
        v_prev_hash := '';
    END IF;
    v_entry_id := 'aud_pack_uninst_' || replace(substr(md5(v_pack_id || ':' || v_ts::text), 1, 16), '-', '');
    v_payload := jsonb_build_object(
        'pack_id', v_pack_id,
        'publisher_id', v_row.publisher_id,
        'pack_version', v_row.pack_version,
        'pack_seq', v_row.pack_seq,
        'deleted_count', jsonb_array_length(v_deleted),
        'deleted_records_count', v_deleted_records,
        'deleted_ui_assets_count', v_deleted_ui_assets,
        'deleted_license_count', v_deleted_licenses,
        'deleted_nodes', v_deleted
    );
    v_hash := encode(
        sha256(convert_to(v_entry_id || '|' || v_actor || '|PACK_UNINSTALLED|' || v_pack_id || '|' || v_payload::text || '|' || btrim(v_prev_hash), 'UTF8')),
        'hex'
    );
    INSERT INTO public.audit_ledger (entry_id, timestamp, actor_principal_id, action, resource, payload, prev_hash, entry_hash)
    VALUES (
        v_entry_id,
        v_ts,
        v_actor,
        'PACK_UNINSTALLED',
        v_pack_id,
        v_payload,
        CASE WHEN btrim(v_prev_hash) <> '' THEN rpad(substr(btrim(v_prev_hash), 1, 64), 64, '0') ELSE NULL END,
        rpad(substr(v_hash, 1, 64), 64, '0')
    );

    RETURN jsonb_build_object(
        'status', 'uninstalled',
        'pack_id', v_pack_id,
        'publisher_id', v_row.publisher_id,
        'pack_version', v_row.pack_version,
        'pack_seq', v_row.pack_seq,
        'deleted_count', jsonb_array_length(v_deleted),
        'deleted_records_count', v_deleted_records,
        'deleted_ui_assets_count', v_deleted_ui_assets,
        'deleted_license_count', v_deleted_licenses,
        'deleted_nodes', v_deleted
    );
END;
$$;


--
-- Name: fn_parse_table_content(text, text, jsonb); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_parse_table_content(raw_text text, mime_type text DEFAULT ''::text, preferred_headers jsonb DEFAULT NULL::jsonb) RETURNS jsonb
    LANGUAGE plpgsql IMMUTABLE
    AS $$
DECLARE
    v_raw text := COALESCE(raw_text, '');
    v_trim text := trim(v_raw);
    v_mime text := lower(trim(COALESCE(mime_type, '')));
    v_pref jsonb := CASE
        WHEN preferred_headers IS NOT NULL AND jsonb_typeof(preferred_headers) = 'array' THEN preferred_headers
        ELSE '[]'::jsonb
    END;
    v_json json;
    v_parsed_ok boolean := false;
    v_arr_len int;
    v_first json;
    v_headers text[] := ARRAY[]::text[];
    v_rows_jb jsonb := '[]'::jsonb;
    v_elem json;
    v_idx int;
    v_j int;
    v_k text;
    v_val_txt text;
    v_row_obj jsonb;
    v_elem_arr_len int;
    v_max_cols int := 0;
    v_delim text;
    v_first_line text;
    v_len int;
    v_pos int := 1;
    v_ch text;
    v_next text;
    v_in_quotes boolean := false;
    v_cell text := '';
    v_cur_row text[] := ARRAY[]::text[];
    v_all_rows jsonb := '[]'::jsonb;
    v_raw_row jsonb;
    v_cell_json json;
BEGIN
    -- 1. Try JSON array path when text starts with "["
    IF left(v_trim, 1) = '[' THEN
        BEGIN
            v_json := v_trim::json;
            IF json_typeof(v_json) = 'array' THEN
                v_parsed_ok := true;
            END IF;
        EXCEPTION WHEN others THEN
            v_parsed_ok := false;
        END;

        IF v_parsed_ok THEN
            v_arr_len := json_array_length(v_json);
            IF v_arr_len = 0 THEN
                SELECT COALESCE(
                    array_agg(COALESCE(NULLIF(trim(el), ''), 'Col ' || ord::text) ORDER BY ord),
                    ARRAY[]::text[]
                )
                INTO v_headers
                FROM jsonb_array_elements_text(v_pref) WITH ORDINALITY AS t(el, ord);

                RETURN jsonb_build_object(
                    'format', 'json',
                    'headers', to_jsonb(COALESCE(v_headers, ARRAY[]::text[])),
                    'rows', '[]'::jsonb
                );
            END IF;

            v_first := v_json->0;
            IF json_typeof(v_first) = 'array' THEN
                -- Matrix format: [["H1","H2"], ["v1","v2"]] or header-only [["H1","H2"]]
                SELECT COALESCE(max(json_array_length(el)), 0)
                INTO v_max_cols
                FROM json_array_elements(v_json) AS el
                WHERE json_typeof(el) = 'array';
                v_max_cols := GREATEST(v_max_cols, json_array_length(v_first));

                FOR v_j IN 0..(v_max_cols - 1) LOOP
                    v_cell_json := CASE WHEN v_j < json_array_length(v_first) THEN v_first->v_j ELSE NULL END;
                    IF v_cell_json IS NULL OR json_typeof(v_cell_json) = 'null' THEN
                        v_val_txt := '';
                    ELSIF json_typeof(v_cell_json) = 'string' THEN
                        v_val_txt := v_first->>v_j;
                    ELSE
                        v_val_txt := v_cell_json::text;
                    END IF;
                    v_headers := array_append(v_headers, COALESCE(NULLIF(trim(v_val_txt), ''), 'Col ' || (v_j + 1)::text));
                END LOOP;

                FOR v_idx IN 1..(v_arr_len - 1) LOOP
                    v_elem := v_json->v_idx;
                    v_row_obj := '{}'::jsonb;
                    IF json_typeof(v_elem) = 'array' THEN
                        v_elem_arr_len := json_array_length(v_elem);
                        FOR v_j IN 1..v_max_cols LOOP
                            IF (v_j - 1) < v_elem_arr_len THEN
                                v_cell_json := v_elem->(v_j - 1);
                                IF v_cell_json IS NULL OR json_typeof(v_cell_json) = 'null' THEN
                                    v_val_txt := '';
                                ELSIF json_typeof(v_cell_json) = 'string' THEN
                                    v_val_txt := v_elem->>(v_j - 1);
                                ELSE
                                    v_val_txt := v_cell_json::text;
                                END IF;
                            ELSE
                                v_val_txt := '';
                            END IF;
                            v_row_obj := v_row_obj || jsonb_build_object(v_headers[v_j], v_val_txt);
                        END LOOP;
                    ELSE
                        FOR v_j IN 1..v_max_cols LOOP
                            v_row_obj := v_row_obj || jsonb_build_object(
                                v_headers[v_j],
                                CASE WHEN v_j = 1 THEN COALESCE(v_elem::text, '') ELSE '' END
                            );
                        END LOOP;
                    END IF;
                    v_rows_jb := v_rows_jb || jsonb_build_array(v_row_obj);
                END LOOP;

                RETURN jsonb_build_object(
                    'format', 'json',
                    'headers', to_jsonb(v_headers),
                    'rows', v_rows_jb
                );
            ELSIF json_typeof(v_first) = 'object' THEN
                -- Array of objects: preserve exact key order via json_object_keys(json)
                FOR v_idx IN 0..(v_arr_len - 1) LOOP
                    v_elem := v_json->v_idx;
                    IF json_typeof(v_elem) = 'object' THEN
                        FOR v_k IN SELECT k FROM json_object_keys(v_elem) AS k LOOP
                            IF v_k IS NOT NULL AND v_k != '' AND NOT (v_k = ANY(v_headers)) THEN
                                v_headers := array_append(v_headers, v_k);
                            END IF;
                        END LOOP;
                    END IF;
                END LOOP;

                IF COALESCE(array_length(v_headers, 1), 0) = 0 THEN
                    SELECT COALESCE(array_agg(el ORDER BY ord), ARRAY['Column 1']::text[])
                    INTO v_headers
                    FROM jsonb_array_elements_text(v_pref) WITH ORDINALITY AS t(el, ord);
                END IF;

                FOR v_idx IN 0..(v_arr_len - 1) LOOP
                    v_elem := v_json->v_idx;
                    v_row_obj := '{}'::jsonb;
                    IF json_typeof(v_elem) = 'object' THEN
                        FOR v_j IN 1..array_length(v_headers, 1) LOOP
                            v_k := v_headers[v_j];
                            v_cell_json := v_elem->v_k;
                            IF v_cell_json IS NULL OR json_typeof(v_cell_json) = 'null' THEN
                                v_val_txt := '';
                            ELSIF json_typeof(v_cell_json) = 'string' THEN
                                v_val_txt := v_elem->>v_k;
                            ELSE
                                v_val_txt := v_cell_json::text;
                            END IF;
                            v_row_obj := v_row_obj || jsonb_build_object(v_k, v_val_txt);
                        END LOOP;
                        v_rows_jb := v_rows_jb || jsonb_build_array(v_row_obj);
                    END IF;
                END LOOP;

                RETURN jsonb_build_object(
                    'format', 'json',
                    'headers', to_jsonb(v_headers),
                    'rows', v_rows_jb
                );
            END IF;
        END IF;
    END IF;

    -- 2. Blank CSV/TSV fallback
    IF v_trim = '' THEN
        SELECT COALESCE(
            array_agg(COALESCE(NULLIF(trim(el), ''), 'Col ' || ord::text) ORDER BY ord),
            ARRAY[]::text[]
        )
        INTO v_headers
        FROM jsonb_array_elements_text(v_pref) WITH ORDINALITY AS t(el, ord);

        RETURN jsonb_build_object(
            'format', CASE WHEN v_mime = 'text/tab-separated-values' THEN 'tsv' ELSE 'csv' END,
            'headers', to_jsonb(COALESCE(v_headers, ARRAY[]::text[])),
            'rows', '[]'::jsonb
        );
    END IF;

    -- 3. RFC-4180 CSV / TSV state machine
    v_first_line := split_part(regexp_replace(v_raw, E'\r\n|\r', E'\n', 'g'), E'\n', 1);
    IF v_mime = 'text/tab-separated-values' OR (position(E'\t' in v_first_line) > 0 AND position(',' in v_first_line) = 0) THEN
        v_delim := E'\t';
    ELSE
        v_delim := ',';
    END IF;

    v_len := length(v_raw);
    WHILE v_pos <= v_len LOOP
        v_ch := substr(v_raw, v_pos, 1);
        v_next := CASE WHEN v_pos < v_len THEN substr(v_raw, v_pos + 1, 1) ELSE '' END;
        IF v_in_quotes THEN
            IF v_ch = '"' AND v_next = '"' THEN
                v_cell := v_cell || '"';
                v_pos := v_pos + 2;
            ELSIF v_ch = '"' THEN
                v_in_quotes := false;
                v_pos := v_pos + 1;
            ELSE
                v_cell := v_cell || v_ch;
                v_pos := v_pos + 1;
            END IF;
        ELSE
            IF v_ch = '"' AND v_cell = '' THEN
                v_in_quotes := true;
                v_pos := v_pos + 1;
            ELSIF v_ch = v_delim THEN
                v_cur_row := array_append(v_cur_row, v_cell);
                v_cell := '';
                v_pos := v_pos + 1;
            ELSIF v_ch = E'\r' AND v_next = E'\n' THEN
                v_cur_row := array_append(v_cur_row, v_cell);
                v_all_rows := v_all_rows || jsonb_build_array(to_jsonb(v_cur_row));
                v_cur_row := ARRAY[]::text[];
                v_cell := '';
                v_pos := v_pos + 2;
            ELSIF v_ch = E'\n' OR v_ch = E'\r' THEN
                v_cur_row := array_append(v_cur_row, v_cell);
                v_all_rows := v_all_rows || jsonb_build_array(to_jsonb(v_cur_row));
                v_cur_row := ARRAY[]::text[];
                v_cell := '';
                v_pos := v_pos + 1;
            ELSE
                v_cell := v_cell || v_ch;
                v_pos := v_pos + 1;
            END IF;
        END IF;
    END LOOP;

    IF v_cell != '' OR COALESCE(array_length(v_cur_row, 1), 0) > 0 THEN
        v_cur_row := array_append(v_cur_row, v_cell);
        v_all_rows := v_all_rows || jsonb_build_array(to_jsonb(v_cur_row));
    END IF;

    v_arr_len := jsonb_array_length(v_all_rows);
    IF v_arr_len = 0 THEN
        RETURN jsonb_build_object(
            'format', CASE WHEN v_delim = E'\t' THEN 'tsv' ELSE 'csv' END,
            'headers', '[]'::jsonb,
            'rows', '[]'::jsonb
        );
    END IF;

    -- Drop trailing blank line after final newline if non-empty rows exist above
    IF v_arr_len > 1 THEN
        v_raw_row := v_all_rows->(v_arr_len - 1);
        IF jsonb_array_length(v_raw_row) = 1 AND COALESCE(v_raw_row->>0, '') = '' THEN
            v_all_rows := v_all_rows - (v_arr_len - 1);
            v_arr_len := v_arr_len - 1;
        END IF;
    END IF;

    SELECT COALESCE(max(jsonb_array_length(el)), 1)
    INTO v_max_cols
    FROM jsonb_array_elements(v_all_rows) AS el;

    v_raw_row := v_all_rows->0;
    FOR v_j IN 0..(v_max_cols - 1) LOOP
        v_val_txt := CASE WHEN v_j < jsonb_array_length(v_raw_row) THEN COALESCE(v_raw_row->>v_j, '') ELSE '' END;
        v_headers := array_append(v_headers, COALESCE(NULLIF(trim(v_val_txt), ''), 'Col ' || (v_j + 1)::text));
    END LOOP;

    FOR v_idx IN 1..(v_arr_len - 1) LOOP
        v_raw_row := v_all_rows->v_idx;
        v_row_obj := '{}'::jsonb;
        FOR v_j IN 1..v_max_cols LOOP
            v_val_txt := CASE WHEN (v_j - 1) < jsonb_array_length(v_raw_row) THEN COALESCE(v_raw_row->>(v_j - 1), '') ELSE '' END;
            v_row_obj := v_row_obj || jsonb_build_object(v_headers[v_j], v_val_txt);
        END LOOP;
        v_rows_jb := v_rows_jb || jsonb_build_array(v_row_obj);
    END LOOP;

    RETURN jsonb_build_object(
        'format', CASE WHEN v_delim = E'\t' THEN 'tsv' ELSE 'csv' END,
        'headers', to_jsonb(v_headers),
        'rows', v_rows_jb
    );
END;
$$;


--
-- Name: fn_resolve_active_mode(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_resolve_active_mode() RETURNS jsonb
    LANGUAGE plpgsql STABLE
    AS $$
DECLARE
    v_auto_data jsonb;
    v_tz_data jsonb;
    v_idle_data jsonb;
    v_ov_data jsonb;

    v_auto_enabled boolean;
    v_tz text;
    v_idle_threshold int;
    v_ov_val jsonb;

    v_baseline_slug text;
    v_now_epoch double precision;
    v_local_ts timestamp without time zone;
    v_local_hour int;

    v_last_msg_ts double precision;
    v_last_run_ts double precision;
    v_last_interactive_ts double precision;
    v_idle_mins double precision;
    v_interactive_running boolean;
    v_is_interactive_active boolean;

    v_ov_mode text;
    v_ov_exp double precision;
    v_ov_set_by text;
    v_ov_upd double precision;
    v_ov_active boolean := false;

    v_active_mode text := NULL;
    v_source text := 'baseline';
    v_yielded_mode text := NULL;

    v_rec record;
    v_sched jsonb;
    v_start_h int;
    v_end_h int;
    v_in_win boolean;
    v_slug text;
    v_yield_flag boolean;

    v_label text := '';
    v_icon text := '✈️';
    v_act_title text := '';
    v_act_data jsonb := '{}'::jsonb;
BEGIN
    SELECT data INTO v_auto_data
    FROM public.catalog_nodes
    WHERE class_path = 'system.mode_auto_enabled' AND kind = 'setting' AND enabled = true LIMIT 1;
    IF v_auto_data IS NULL OR public.fn_setting_value_error(v_auto_data) <> '' OR jsonb_typeof(v_auto_data->'value') <> 'boolean' THEN
        RAISE EXCEPTION '[1004] Missing, disabled, or invalid system.mode_auto_enabled setting (zero-default policy).';
    END IF;
    v_auto_enabled := (v_auto_data->>'value')::boolean;

    SELECT data INTO v_tz_data
    FROM public.catalog_nodes
    WHERE class_path = 'system.mode_timezone' AND kind = 'setting' AND enabled = true LIMIT 1;
    IF v_tz_data IS NULL OR public.fn_setting_value_error(v_tz_data) <> '' OR jsonb_typeof(v_tz_data->'value') <> 'string' THEN
        RAISE EXCEPTION '[1004] Missing, disabled, or invalid system.mode_timezone setting (zero-default policy).';
    END IF;
    v_tz := btrim(v_tz_data->>'value');
    IF NOT EXISTS (SELECT 1 FROM pg_timezone_names WHERE name = v_tz) THEN
        RAISE EXCEPTION '[1004] Unknown PostgreSQL timezone in system.mode_timezone: %', v_tz;
    END IF;

    SELECT data INTO v_idle_data
    FROM public.catalog_nodes
    WHERE class_path = 'system.mode_idle_minutes' AND kind = 'setting' AND enabled = true LIMIT 1;
    IF v_idle_data IS NULL OR public.fn_setting_value_error(v_idle_data) <> '' OR (v_idle_data->>'value_type') <> 'integer' THEN
        RAISE EXCEPTION '[1004] Missing, disabled, or invalid system.mode_idle_minutes setting (zero-default policy).';
    END IF;
    v_idle_threshold := (v_idle_data->>'value')::int;
    IF v_idle_threshold < 1 OR v_idle_threshold > 240 THEN
        RAISE EXCEPTION '[1004] system.mode_idle_minutes out of range 1..240: %', v_idle_threshold;
    END IF;

    SELECT data INTO v_ov_data
    FROM public.catalog_nodes
    WHERE class_path = 'system.mode_override' AND kind = 'setting' AND enabled = true LIMIT 1;
    IF v_ov_data IS NULL OR public.fn_setting_value_error(v_ov_data) <> '' OR jsonb_typeof(v_ov_data->'value') <> 'object' THEN
        RAISE EXCEPTION '[1004] Missing, disabled, or invalid system.mode_override setting (zero-default policy).';
    END IF;
    v_ov_val := v_ov_data->'value';

    SELECT regexp_replace(class_path, '^system\.mode\.', '') INTO v_baseline_slug
    FROM public.catalog_nodes
    WHERE kind = 'mode'
      AND enabled = true
      AND class_path LIKE 'system.mode.%'
      AND COALESCE((data->>'is_baseline')::boolean, false) = true
    ORDER BY class_path ASC
    LIMIT 1;
    IF v_baseline_slug IS NULL OR btrim(v_baseline_slug) = '' THEN
        RAISE EXCEPTION '[1004] Missing enabled baseline system.mode.* node with is_baseline=true (zero-default policy).';
    END IF;

    v_now_epoch := EXTRACT(EPOCH FROM clock_timestamp());
    v_local_ts := (clock_timestamp() AT TIME ZONE v_tz);
    v_local_hour := EXTRACT(HOUR FROM v_local_ts)::int;

    -- Combined interactive heartbeat: user room/wingman messages + whitelisted interactive workflows
    SELECT MAX(created_at) INTO v_last_msg_ts
    FROM public.messages
    WHERE role = 'user';

    SELECT MAX(COALESCE(updated_at, created_at)) INTO v_last_run_ts
    FROM public.workflow_runs
    WHERE workflow_id = ANY(ARRAY[
        'wf_room_public_post',
        'wf_room_orchestration',
        'wf_cognitive_core',
        'wf_tool_loop',
        'wf_cognition_prompt_simulate'
    ]);

    SELECT EXISTS (
        SELECT 1
        FROM public.workflow_runs
        WHERE status = 'running'
          AND workflow_id = ANY(ARRAY[
              'wf_room_public_post',
              'wf_room_orchestration',
              'wf_cognitive_core',
              'wf_tool_loop',
              'wf_cognition_prompt_simulate'
          ])
    ) INTO v_interactive_running;

    v_last_interactive_ts := GREATEST(COALESCE(v_last_msg_ts, 0), COALESCE(v_last_run_ts, 0));
    IF v_last_interactive_ts > 0 THEN
        v_idle_mins := GREATEST(0.0, (v_now_epoch - v_last_interactive_ts) / 60.0);
    ELSE
        v_idle_mins := NULL;
    END IF;
    v_is_interactive_active := COALESCE(v_interactive_running, false)
        OR (v_idle_mins IS NOT NULL AND v_idle_mins < v_idle_threshold);

    -- 1. Check manual override first (with legacy slug alias support)
    v_ov_mode := lower(NULLIF(btrim(COALESCE(v_ov_val->>'mode', '')), ''));
    v_ov_exp := CASE
        WHEN jsonb_typeof(v_ov_val->'expires_at') = 'number' THEN (v_ov_val->>'expires_at')::double precision
        ELSE NULL
    END;
    v_ov_set_by := NULLIF(btrim(COALESCE(v_ov_val->>'set_by', '')), '');
    v_ov_upd := CASE
        WHEN jsonb_typeof(v_ov_val->'updated_at') = 'number' THEN (v_ov_val->>'updated_at')::double precision
        ELSE NULL
    END;

    IF v_ov_mode IS NOT NULL AND (v_ov_exp IS NULL OR v_ov_exp > v_now_epoch) THEN
        IF NOT EXISTS (
            SELECT 1 FROM public.catalog_nodes
            WHERE class_path = 'system.mode.' || v_ov_mode AND kind = 'mode' AND enabled = true
        ) THEN
            IF v_ov_mode = 'default' THEN
                v_ov_mode := v_baseline_slug;
            ELSIF v_ov_mode = 'sleep' THEN
                v_ov_mode := 'afterburner';
            END IF;
        END IF;

        IF EXISTS (
            SELECT 1 FROM public.catalog_nodes
            WHERE class_path = 'system.mode.' || v_ov_mode
              AND kind = 'mode'
              AND enabled = true
        ) THEN
            v_active_mode := v_ov_mode;
            v_source := 'manual_override';
            v_ov_active := true;
        END IF;
    END IF;

    -- 2. Check automatic schedules when enabled
    IF v_active_mode IS NULL AND v_auto_enabled THEN
        FOR v_rec IN
            SELECT class_path, data
            FROM public.catalog_nodes
            WHERE kind = 'mode'
              AND enabled = true
              AND class_path LIKE 'system.mode.%'
              AND COALESCE((data->>'is_baseline')::boolean, false) = false
              AND jsonb_exists(data, 'auto_schedule')
              AND jsonb_typeof(data->'auto_schedule') = 'object'
            ORDER BY
                CASE WHEN jsonb_typeof(data->'auto_schedule'->'priority') = 'number'
                     THEN (data->'auto_schedule'->>'priority')::int ELSE 0 END DESC,
                class_path ASC
        LOOP
            v_sched := v_rec.data->'auto_schedule';
            CONTINUE WHEN jsonb_typeof(v_sched->'start_hour') <> 'number'
                       OR jsonb_typeof(v_sched->'end_hour') <> 'number';
            v_start_h := (v_sched->>'start_hour')::int;
            v_end_h := (v_sched->>'end_hour')::int;
            CONTINUE WHEN v_start_h < 0 OR v_start_h > 23 OR v_end_h < 0 OR v_end_h > 23;

            IF v_start_h < v_end_h THEN
                v_in_win := (v_local_hour >= v_start_h AND v_local_hour < v_end_h);
            ELSIF v_start_h > v_end_h THEN
                v_in_win := (v_local_hour >= v_start_h OR v_local_hour < v_end_h);
            ELSE
                v_in_win := true;
            END IF;

            IF v_in_win THEN
                v_slug := regexp_replace(v_rec.class_path, '^system\.mode\.', '');
                v_yield_flag := COALESCE((v_sched->>'yield_on_interactive')::boolean, false);
                IF v_yield_flag AND v_is_interactive_active THEN
                    v_active_mode := v_baseline_slug;
                    v_source := 'yielded_interactive';
                    v_yielded_mode := v_slug;
                ELSE
                    v_active_mode := v_slug;
                    v_source := 'auto_schedule';
                END IF;
                EXIT;
            END IF;
        END LOOP;
    END IF;

    -- 3. Fallback baseline
    IF v_active_mode IS NULL THEN
        v_active_mode := v_baseline_slug;
        v_source := 'baseline';
    END IF;

    SELECT title, data INTO v_act_title, v_act_data
    FROM public.catalog_nodes
    WHERE class_path = 'system.mode.' || v_active_mode
      AND kind = 'mode'
    LIMIT 1;
    v_label := COALESCE(NULLIF(btrim(COALESCE(v_act_data->>'label', '')), ''), NULLIF(btrim(COALESCE(v_act_title, '')), ''), initcap(v_active_mode));
    v_icon := COALESCE(NULLIF(btrim(COALESCE(v_act_data->>'icon', '')), ''), '🎛️');

    RETURN jsonb_build_object(
        'active_mode', v_active_mode,
        'active_mode_class_path', 'system.mode.' || v_active_mode,
        'baseline_mode', v_baseline_slug,
        'label', v_label,
        'icon', v_icon,
        'source', v_source,
        'yielded_mode', v_yielded_mode,
        'local_time', to_char(v_local_ts, 'YYYY-MM-DD HH24:MI:SS'),
        'local_hour', v_local_hour,
        'timezone', v_tz,
        'auto_enabled', v_auto_enabled,
        'idle_threshold_minutes', v_idle_threshold,
        'minutes_since_last_interactive', CASE WHEN v_idle_mins IS NOT NULL THEN round(v_idle_mins::numeric, 1) ELSE NULL END,
        'interactive_running', COALESCE(v_interactive_running, false),
        'override', jsonb_build_object(
            'mode', CASE WHEN v_ov_active THEN v_ov_mode ELSE NULL END,
            'expires_at', CASE WHEN v_ov_active THEN v_ov_exp ELSE NULL END,
            'set_by', CASE WHEN v_ov_active THEN v_ov_set_by ELSE NULL END,
            'updated_at', CASE WHEN v_ov_active THEN v_ov_upd ELSE NULL END,
            'is_active', v_ov_active
        )
    );
END;
$$;


--
-- Name: fn_resolve_cron_workflows(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_resolve_cron_workflows() RETURNS TABLE(node_id text, class_path text, owner_principal_id text, tag text, cron_expression text, active_mode text, schedule_source text)
    LANGUAGE plpgsql STABLE
    AS $$
DECLARE
    v_mode_json jsonb;
    v_mode text;
    v_mode_cp text;
    v_baseline text;
BEGIN
    v_mode_json := public.fn_resolve_active_mode();
    v_mode := v_mode_json->>'active_mode';
    v_mode_cp := v_mode_json->>'active_mode_class_path';
    v_baseline := v_mode_json->>'baseline_mode';

    RETURN QUERY
    SELECT
        wf.node_id,
        wf.class_path,
        wf.owner_principal_id,
        wf.data->>'tag' AS tag,
        CASE
            WHEN v_mode <> v_baseline
                 AND ov_cron.override_id IS NOT NULL
                 AND jsonb_typeof(ov_cron.override_value) = 'string'
                 AND NULLIF(btrim(ov_cron.override_value #>> '{}'), '') IS NOT NULL
                THEN btrim(ov_cron.override_value #>> '{}')
            ELSE COALESCE(wf.data->>'cron_expression', '')
        END AS cron_expression,
        v_mode AS active_mode,
        CASE
            WHEN v_mode <> v_baseline
                 AND ov_cron.override_id IS NOT NULL
                 AND jsonb_typeof(ov_cron.override_value) = 'string'
                 AND NULLIF(btrim(ov_cron.override_value #>> '{}'), '') IS NOT NULL
                THEN 'mode:' || v_mode_cp
            ELSE 'baseline'
        END AS schedule_source
    FROM public.catalog_nodes wf
    LEFT JOIN public.mode_overrides ov_cron
        ON v_mode <> v_baseline
       AND ov_cron.mode_class_path = v_mode_cp
       AND ov_cron.target_class_path = wf.class_path
       AND ov_cron.target_kind = 'workflow'
       AND ov_cron.field_name = 'cron_expression'
    LEFT JOIN public.mode_overrides ov_en
        ON v_mode <> v_baseline
       AND ov_en.mode_class_path = v_mode_cp
       AND ov_en.target_class_path = wf.class_path
       AND ov_en.target_kind = 'workflow'
       AND ov_en.field_name = 'enabled'
    WHERE wf.kind = 'workflow'
      AND 'cron' = ANY(wf.allowed_surfaces)
      AND COALESCE(
          CASE
              WHEN v_mode <> v_baseline AND ov_en.override_id IS NOT NULL AND jsonb_typeof(ov_en.override_value) = 'boolean'
              THEN (ov_en.override_value #>> '{}')::boolean
              ELSE NULL
          END,
          wf.enabled,
          true
      ) IS TRUE;
END;
$$;


--
-- Name: fn_resolve_effective_engine_states(text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_resolve_effective_engine_states(p_mode_class_path text DEFAULT NULL::text) RETURNS TABLE(engine_id text, class_path text, node_id text, title text, backend text, device_id text, port integer, container_name text, baseline_desired_state text, effective_desired_state text, mode_class_path text, effective_source text)
    LANGUAGE plpgsql STABLE
    AS $$
DECLARE
    v_mode_json jsonb;
    v_mode_cp text := btrim(COALESCE(p_mode_class_path, ''));
    v_baseline_cp text;
    v_inst text;
BEGIN
    v_mode_json := public.fn_resolve_active_mode();
    v_baseline_cp := 'system.mode.' || (v_mode_json->>'baseline_mode');
    IF v_mode_cp = '' THEN
        v_mode_cp := v_mode_json->>'active_mode_class_path';
    END IF;

    SELECT COALESCE(NULLIF(btrim(n.class_path), ''), 'flock') INTO v_inst
    FROM public.catalog_nodes n
    WHERE n.kind = 'instance'
    LIMIT 1;

    RETURN QUERY
    WITH base_eng AS (
        SELECT
            COALESCE(NULLIF(btrim(e.data->>'engine_id'), ''), regexp_replace(e.node_id, '^engine_', '')) AS eng_id,
            e.class_path AS cp,
            e.node_id AS nid,
            e.title AS tit,
            lower(COALESCE(e.data->>'backend', '')) AS bk,
            COALESCE(NULLIF(btrim(e.data->>'device_id'), ''), '0') AS dev,
            CASE
                WHEN COALESCE(btrim(e.data->>'port'), '') <> '' AND pg_input_is_valid(btrim(e.data->>'port'), 'integer')
                THEN btrim(e.data->>'port')::int
                ELSE NULL::int
            END AS p_port,
            COALESCE(
                NULLIF(btrim(e.data->>'container_name'), ''),
                CASE
                    WHEN lower(COALESCE(e.data->>'backend', '')) = 'cpu_onnx' THEN v_inst || '_embed0'
                    ELSE v_inst || '_engine' || COALESCE(NULLIF(btrim(e.data->>'device_id'), ''), '0')
                END
            ) AS ctr,
            CASE
                WHEN lower(btrim(COALESCE(e.data->>'desired_state', ''))) IN ('loaded', 'unloaded') THEN lower(btrim(e.data->>'desired_state'))
                WHEN COALESCE((e.data->>'is_boot_preset')::boolean, false) THEN 'loaded'
                ELSE 'unloaded'
            END AS base_des
        FROM public.catalog_nodes e
        WHERE e.kind = 'cognitive_engine'
          AND e.class_path <> 'system.default.cognitive_engine'
          AND e.enabled = true
          AND lower(COALESCE(e.data->>'backend', '')) IN ('vllm', 'llama_cpp', 'cpu_onnx')
    )
    SELECT
        b.eng_id,
        b.cp,
        b.nid,
        b.tit,
        b.bk,
        b.dev,
        b.p_port,
        b.ctr,
        b.base_des,
        CASE
            WHEN v_mode_cp <> v_baseline_cp
                 AND mo.override_id IS NOT NULL
                 AND jsonb_typeof(mo.override_value) = 'string'
                 AND lower(btrim(mo.override_value #>> '{}')) IN ('loaded', 'unloaded')
            THEN lower(btrim(mo.override_value #>> '{}'))
            ELSE b.base_des
        END AS effective_desired_state,
        v_mode_cp,
        CASE
            WHEN v_mode_cp <> v_baseline_cp
                 AND mo.override_id IS NOT NULL
                 AND jsonb_typeof(mo.override_value) = 'string'
                 AND lower(btrim(mo.override_value #>> '{}')) IN ('loaded', 'unloaded')
            THEN 'mode:' || v_mode_cp
            ELSE 'base'
        END AS effective_source
    FROM base_eng b
    LEFT JOIN public.mode_overrides mo
        ON v_mode_cp <> v_baseline_cp
       AND mo.mode_class_path = v_mode_cp
       AND mo.target_class_path = b.cp
       AND mo.target_kind = 'cognitive_engine'
       AND mo.field_name = 'desired_state'
    ORDER BY b.p_port ASC NULLS LAST, b.cp ASC;
END;
$$;


--
-- Name: fn_resolve_effective_persona(text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_resolve_effective_persona(p_ref text) RETURNS jsonb
    LANGUAGE plpgsql STABLE
    AS $$
DECLARE
    v_ref text := btrim(COALESCE(p_ref, ''));
    v_row public.catalog_nodes%ROWTYPE;
    v_mode_json jsonb;
    v_mode text;
    v_mode_cp text;
    v_baseline text;
    v_ov_prof text;
    v_ov_enabled boolean;
    v_base_prof text;
    v_eff_prof text;
    v_eff_enabled boolean;
    v_src text := 'base';
    v_merged_data jsonb;
BEGIN
    IF v_ref = '' THEN
        RETURN jsonb_build_object('found', false);
    END IF;

    SELECT * INTO v_row
    FROM public.catalog_nodes
    WHERE kind = 'persona'
      AND (
          lower(node_id) = lower(v_ref)
          OR lower(title) = lower(v_ref)
          OR lower(node_id) = 'ident_' || lower(v_ref)
          OR lower(class_path) = lower(v_ref)
          OR lower(v_ref) = ANY(
              SELECT lower(elem)
              FROM jsonb_array_elements_text(
                  CASE WHEN jsonb_typeof(data->'aliases') = 'array' THEN data->'aliases' ELSE '[]'::jsonb END
              ) AS elem
          )
      )
    LIMIT 1;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('found', false);
    END IF;

    v_mode_json := public.fn_resolve_active_mode();
    v_mode := v_mode_json->>'active_mode';
    v_mode_cp := v_mode_json->>'active_mode_class_path';
    v_baseline := v_mode_json->>'baseline_mode';

    v_base_prof := COALESCE(NULLIF(btrim(v_row.data->>'cognitive_profile_id'), ''), '');
    v_eff_prof := v_base_prof;
    v_eff_enabled := v_row.enabled;
    v_merged_data := COALESCE(v_row.data, '{}'::jsonb);

    IF v_mode <> v_baseline AND v_row.class_path <> 'identity.system.instance' THEN
        SELECT
            MAX(CASE WHEN field_name = 'cognitive_profile_id' AND jsonb_typeof(override_value) = 'string' THEN btrim(override_value #>> '{}') END),
            BOOL_OR(field_name = 'enabled' AND jsonb_typeof(override_value) = 'boolean')
        INTO v_ov_prof, v_ov_enabled
        FROM public.mode_overrides
        WHERE mode_class_path = v_mode_cp
          AND target_class_path = v_row.class_path
          AND target_kind = 'persona';

        IF v_ov_prof IS NOT NULL AND v_ov_prof <> '' THEN
            v_eff_prof := v_ov_prof;
            v_merged_data := jsonb_set(v_merged_data, '{cognitive_profile_id}', to_jsonb(v_eff_prof), true);
            v_src := 'mode:' || v_mode_cp;
        END IF;

        IF v_row.is_locked IS NOT TRUE THEN
            SELECT (override_value #>> '{}')::boolean INTO v_ov_enabled
            FROM public.mode_overrides
            WHERE mode_class_path = v_mode_cp
              AND target_class_path = v_row.class_path
              AND target_kind = 'persona'
              AND field_name = 'enabled'
              AND jsonb_typeof(override_value) = 'boolean'
            LIMIT 1;
            IF FOUND THEN
                v_eff_enabled := v_ov_enabled;
                v_src := 'mode:' || v_mode_cp;
            END IF;
        END IF;
    END IF;

    RETURN jsonb_build_object(
        'found', true,
        'class_path', v_row.class_path,
        'node_id', v_row.node_id,
        'principal_id', v_row.node_id,
        'display_name', v_row.title,
        'type', COALESCE(v_row.data->>'type', 'persona'),
        'enabled', v_eff_enabled,
        'base_enabled', v_row.enabled,
        'is_locked', v_row.is_locked,
        'cognitive_profile_id', v_eff_prof,
        'base_cognitive_profile_id', v_base_prof,
        'data', v_merged_data,
        'metadata', v_merged_data,
        'active_mode', v_mode,
        'effective_source', v_src
    );
END;
$$;


--
-- Name: fn_resolve_effective_workpool(text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_resolve_effective_workpool(p_ref text) RETURNS TABLE(class_path text, node_id text, pool_id text, title text, description text, enabled boolean, is_locked boolean, cooldown_sec integer, base_strategy text, strategy text, base_members jsonb, members jsonb, active_mode text, effective_source text)
    LANGUAGE plpgsql STABLE
    AS $$
DECLARE
    v_ref text := btrim(COALESCE(p_ref, ''));
    v_mode_json jsonb;
    v_mode text;
    v_mode_cp text;
    v_baseline text;
BEGIN
    IF v_ref = '' THEN
        RETURN;
    END IF;

    v_mode_json := public.fn_resolve_active_mode();
    v_mode := v_mode_json->>'active_mode';
    v_mode_cp := v_mode_json->>'active_mode_class_path';
    v_baseline := v_mode_json->>'baseline_mode';

    RETURN QUERY
    WITH target AS (
        SELECT w.*
        FROM public.catalog_nodes w
        WHERE w.kind = 'workpool'
          AND (
              w.class_path = v_ref
              OR w.node_id = v_ref
              OR w.data->>'pool_id' = v_ref
              OR w.class_path = 'cognition.workpool.' || v_ref
          )
        ORDER BY (w.data->>'pool_id' = v_ref OR w.class_path = v_ref) DESC
        LIMIT 1
    ),
    ov AS (
        SELECT
            MAX(CASE WHEN mo.field_name = 'strategy' AND jsonb_typeof(mo.override_value) = 'string'
                     THEN lower(btrim(mo.override_value #>> '{}')) END) AS ov_strategy,
            (SELECT mo2.override_value FROM public.mode_overrides mo2
             WHERE v_mode <> v_baseline
               AND mo2.mode_class_path = v_mode_cp
               AND mo2.target_class_path = t.class_path
               AND mo2.target_kind = 'workpool'
               AND mo2.field_name = 'members'
               AND jsonb_typeof(mo2.override_value) = 'array'
               AND jsonb_array_length(mo2.override_value) > 0
             LIMIT 1) AS ov_members
        FROM target t
        LEFT JOIN public.mode_overrides mo
            ON v_mode <> v_baseline
           AND mo.mode_class_path = v_mode_cp
           AND mo.target_class_path = t.class_path
           AND mo.target_kind = 'workpool'
        GROUP BY t.class_path
    )
    SELECT
        t.class_path,
        t.node_id,
        COALESCE(NULLIF(btrim(t.data->>'pool_id'), ''), regexp_replace(t.node_id, '^workpool_', '')) AS pool_id,
        t.title,
        t.description,
        t.enabled,
        t.is_locked,
        CASE
            WHEN COALESCE(t.data->>'cooldown_sec', '') <> '' AND pg_input_is_valid(t.data->>'cooldown_sec', 'integer')
            THEN GREATEST(0, LEAST(600, (t.data->>'cooldown_sec')::int))
            ELSE 60
        END AS cooldown_sec,
        COALESCE(NULLIF(btrim(t.data->>'strategy'), ''), 'priority_fallback') AS base_strategy,
        CASE
            WHEN o.ov_strategy IN ('priority_fallback', 'round_robin', 'least_busy') THEN o.ov_strategy
            ELSE COALESCE(NULLIF(btrim(t.data->>'strategy'), ''), 'priority_fallback')
        END AS strategy,
        CASE WHEN jsonb_typeof(t.data->'members') = 'array' THEN t.data->'members' ELSE '[]'::jsonb END AS base_members,
        COALESCE(o.ov_members, CASE WHEN jsonb_typeof(t.data->'members') = 'array' THEN t.data->'members' ELSE '[]'::jsonb END) AS members,
        v_mode AS active_mode,
        CASE
            WHEN (o.ov_strategy IN ('priority_fallback', 'round_robin', 'least_busy')) OR (o.ov_members IS NOT NULL)
            THEN 'mode:' || v_mode_cp
            ELSE 'base'
        END AS effective_source
    FROM target t
    LEFT JOIN ov o ON true;
END;
$$;


--
-- Name: fn_resolve_instance_url(text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_resolve_instance_url(raw_url text) RETURNS text
    LANGUAGE plpgsql STABLE
    AS $_$
DECLARE
    eff_offset integer;
BEGIN
    SELECT CASE
        WHEN COALESCE(data->>'port_offset', '') ~ '^[0-9]+$' THEN (data->>'port_offset')::int
        ELSE NULL
    END
    INTO eff_offset
    FROM public.catalog_nodes
    WHERE kind = 'instance' AND (enabled IS NOT FALSE)
    LIMIT 1;

    IF eff_offset IS NULL OR eff_offset < 0 THEN
        RETURN '';
    END IF;

    RETURN public.fn_resolve_instance_url(raw_url, eff_offset);
END;
$_$;


--
-- Name: fn_resolve_instance_url(text, integer); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_resolve_instance_url(raw_url text, explicit_offset integer) RETURNS text
    LANGUAGE plpgsql STABLE
    AS $_$
DECLARE
    cleaned text := btrim(COALESCE(raw_url, ''));
    m text[];
    base_port integer;
    final_port integer;
BEGIN
    IF cleaned = '' OR explicit_offset IS NULL OR explicit_offset < 0 THEN
        RETURN '';
    END IF;
    WHILE right(cleaned, 1) = '/' LOOP
        cleaned := left(cleaned, length(cleaned) - 1);
    END LOOP;
    IF cleaned !~ '^https?://[^/?#]+' THEN
        RETURN '';
    END IF;

    m := regexp_match(cleaned, '^(https?://(?:\[[0-9A-Fa-f:]+\]|[^/?#:]+)):([0-9]{1,5})(/.*)?$');
    IF m IS NULL THEN
        RETURN cleaned;
    END IF;

    base_port := m[2]::int;
    final_port := base_port + explicit_offset;
    IF base_port < 1 OR final_port < 1 OR final_port > 65535 THEN
        RETURN '';
    END IF;

    RETURN m[1] || ':' || final_port::text || COALESCE(m[3], '');
END;
$_$;


--
-- Name: fn_resolve_principal_token_quota(text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_resolve_principal_token_quota(p_principal_id text) RETURNS jsonb
    LANGUAGE plpgsql STABLE
    AS $_$
DECLARE
    v_pid text := btrim(COALESCE(p_principal_id, ''));
    v_user_data jsonb := NULL;
    v_role_id text := NULL;
    v_role_data jsonb := NULL;
    v_exempt boolean := false;
    v_local_limit bigint := NULL;
    v_cloud_limit bigint := NULL;
    v_local_src text := 'unlimited';
    v_cloud_src text := 'unlimited';
BEGIN
    IF v_pid = '' THEN
        v_pid := 'guest';
    END IF;

    IF v_pid IN ('system', 'principal_system', 'principal_operator') THEN
        RETURN jsonb_build_object(
            'principal_id', v_pid,
            'role_id', CASE WHEN v_pid = 'principal_operator' THEN 'admin' ELSE 'system' END,
            'exempt', true,
            'token_quota_local', NULL::bigint,
            'token_quota_cloud', NULL::bigint,
            'local_source', 'exempt',
            'cloud_source', 'exempt'
        );
    END IF;

    SELECT data, NULLIF(btrim(COALESCE(data->>'role', '')), '')
    INTO v_user_data, v_role_id
    FROM public.catalog_nodes
    WHERE kind IN ('user', 'persona')
      AND node_id = v_pid
    LIMIT 1;

    IF v_role_id IS NULL THEN
        IF v_pid IN ('guest', 'ident_guest') OR v_pid LIKE 'guest:%' THEN
            v_role_id := 'guest';
        ELSE
            -- Unknown unseeded user fails closed onto guest quota posture
            v_role_id := 'guest';
        END IF;
    END IF;

    SELECT data INTO v_role_data
    FROM public.catalog_nodes
    WHERE kind = 'role'
      AND node_id = v_role_id
    LIMIT 1;

    v_exempt := (lower(v_role_id) IN ('admin', 'system'))
        OR (
            v_user_data IS NOT NULL
            AND jsonb_typeof(v_user_data->'token_quota_exempt') = 'boolean'
            AND (v_user_data->>'token_quota_exempt')::boolean = true
        );

    IF v_exempt THEN
        RETURN jsonb_build_object(
            'principal_id', v_pid,
            'role_id', lower(v_role_id),
            'exempt', true,
            'token_quota_local', NULL::bigint,
            'token_quota_cloud', NULL::bigint,
            'local_source', 'exempt',
            'cloud_source', 'exempt'
        );
    END IF;

    IF v_user_data IS NOT NULL
       AND jsonb_exists(v_user_data, 'token_quota_local')
       AND jsonb_typeof(v_user_data->'token_quota_local') = 'number'
       AND (v_user_data->>'token_quota_local') ~ '^[0-9]{1,15}$' THEN
        v_local_limit := (v_user_data->>'token_quota_local')::bigint;
        v_local_src := 'user_override';
    ELSIF v_role_data IS NOT NULL
       AND jsonb_exists(v_role_data, 'token_quota_local')
       AND jsonb_typeof(v_role_data->'token_quota_local') = 'number'
       AND (v_role_data->>'token_quota_local') ~ '^[0-9]{1,15}$' THEN
        v_local_limit := (v_role_data->>'token_quota_local')::bigint;
        v_local_src := 'role_default';
    ELSE
        v_local_limit := NULL;
        v_local_src := 'unlimited';
    END IF;

    IF v_user_data IS NOT NULL
       AND jsonb_exists(v_user_data, 'token_quota_cloud')
       AND jsonb_typeof(v_user_data->'token_quota_cloud') = 'number'
       AND (v_user_data->>'token_quota_cloud') ~ '^[0-9]{1,15}$' THEN
        v_cloud_limit := (v_user_data->>'token_quota_cloud')::bigint;
        v_cloud_src := 'user_override';
    ELSIF v_role_data IS NOT NULL
       AND jsonb_exists(v_role_data, 'token_quota_cloud')
       AND jsonb_typeof(v_role_data->'token_quota_cloud') = 'number'
       AND (v_role_data->>'token_quota_cloud') ~ '^[0-9]{1,15}$' THEN
        v_cloud_limit := (v_role_data->>'token_quota_cloud')::bigint;
        v_cloud_src := 'role_default';
    ELSE
        v_cloud_limit := NULL;
        v_cloud_src := 'unlimited';
    END IF;

    RETURN jsonb_build_object(
        'principal_id', v_pid,
        'role_id', lower(v_role_id),
        'exempt', false,
        'token_quota_local', v_local_limit,
        'token_quota_cloud', v_cloud_limit,
        'local_source', v_local_src,
        'cloud_source', v_cloud_src
    );
END;
$_$;


--
-- Name: fn_resolve_setting(text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_resolve_setting(p_setting_class_path text) RETURNS jsonb
    LANGUAGE plpgsql STABLE
    AS $$
DECLARE
    v_cp text := btrim(COALESCE(p_setting_class_path, ''));
    v_base public.catalog_nodes%ROWTYPE;
    v_base_err text;
    v_mode_json jsonb;
    v_active_mode text;
    v_active_mode_cp text;
    v_baseline_mode text;
    v_eff_val jsonb;
    v_eff_src text := 'base';
    v_cand_val jsonb;
BEGIN
    IF v_cp = '' THEN
        RAISE EXCEPTION '[1004] Setting class_path is required.';
    END IF;

    SELECT * INTO v_base
    FROM public.catalog_nodes
    WHERE class_path = v_cp
      AND kind = 'setting'
      AND enabled = true
      AND class_path <> 'system.default.setting'
    LIMIT 1;
    IF NOT FOUND THEN
        RAISE EXCEPTION '[1004] Setting not found or disabled: %', v_cp;
    END IF;
    v_base_err := public.fn_setting_value_error(v_base.data);
    IF v_base_err <> '' THEN
        RAISE EXCEPTION '%', v_base_err;
    END IF;

    -- Guard 1: Core mode-resolution settings NEVER call fn_resolve_active_mode()
    IF v_cp = ANY(ARRAY[
        'system.mode_auto_enabled',
        'system.mode_timezone',
        'system.mode_idle_minutes',
        'system.mode_override'
    ]) THEN
        RETURN jsonb_build_object(
            'class_path', v_cp,
            'domain', v_base.domain,
            'value_type', v_base.data->>'value_type',
            'value', v_base.data->'value',
            'base_value', v_base.data->'value',
            'effective_source', 'base',
            'active_mode', NULL::text
        );
    END IF;

    v_eff_val := v_base.data->'value';
    v_mode_json := public.fn_resolve_active_mode();
    v_active_mode := v_mode_json->>'active_mode';
    v_active_mode_cp := v_mode_json->>'active_mode_class_path';
    v_baseline_mode := v_mode_json->>'baseline_mode';

    IF v_active_mode <> v_baseline_mode AND v_base.class_path NOT LIKE 'identity.user.%' AND v_base.is_locked IS NOT TRUE THEN
        SELECT mo.override_value INTO v_cand_val
        FROM public.mode_overrides mo
        WHERE mo.mode_class_path = v_active_mode_cp
          AND mo.target_class_path = v_cp
          AND mo.target_kind = 'setting'
          AND mo.field_name = 'value'
        LIMIT 1;
        IF FOUND AND public.fn_setting_value_error(jsonb_set(v_base.data, '{value}', v_cand_val, true)) = '' THEN
            v_eff_val := v_cand_val;
            v_eff_src := 'mode:' || v_active_mode_cp;
        END IF;
    END IF;

    RETURN jsonb_build_object(
        'class_path', v_cp,
        'domain', v_base.domain,
        'value_type', v_base.data->>'value_type',
        'value', v_eff_val,
        'base_value', v_base.data->'value',
        'effective_source', v_eff_src,
        'active_mode', v_active_mode
    );
END;
$$;


--
-- Name: fn_resolve_worker_public_url(text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_resolve_worker_public_url(p_worker_class_path text) RETURNS text
    LANGUAGE plpgsql STABLE
    AS $_$
DECLARE
    eff_offset integer;
BEGIN
    SELECT CASE
        WHEN COALESCE(data->>'port_offset', '') ~ '^[0-9]+$' THEN (data->>'port_offset')::int
        ELSE NULL
    END
    INTO eff_offset
    FROM public.catalog_nodes
    WHERE kind = 'instance' AND (enabled IS NOT FALSE)
    LIMIT 1;

    IF eff_offset IS NULL OR eff_offset < 0 THEN
        RAISE EXCEPTION '[1004] Instance node missing valid port_offset for fn_resolve_worker_public_url (zero-default policy).';
    END IF;

    RETURN public.fn_resolve_worker_public_url(p_worker_class_path, eff_offset);
END;
$_$;


--
-- Name: fn_resolve_worker_public_url(text, integer); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_resolve_worker_public_url(p_worker_class_path text, p_port_offset integer) RETURNS text
    LANGUAGE plpgsql STABLE
    AS $_$
DECLARE
    cleaned_cp text := btrim(COALESCE(p_worker_class_path, ''));
    w_public_host text;
    w_port_str text;
    w_port integer;
    eff_port integer;
BEGIN
    IF cleaned_cp = '' THEN
        RAISE EXCEPTION '[1004] Worker class_path is required for fn_resolve_worker_public_url (zero-default policy).';
    END IF;
    IF p_port_offset IS NULL OR p_port_offset < 0 THEN
        RAISE EXCEPTION '[1004] Explicit non-negative port_offset is required for fn_resolve_worker_public_url (zero-default policy).';
    END IF;

    SELECT
        btrim(COALESCE(data->>'public_host', '')),
        btrim(COALESCE(data->>'port', ''))
    INTO w_public_host, w_port_str
    FROM public.catalog_nodes
    WHERE kind = 'worker'
      AND enabled = true
      AND class_path = cleaned_cp
    LIMIT 1;

    IF NOT FOUND THEN
        RAISE EXCEPTION '[1004] Worker node ''%'' not found or disabled (zero-default policy).', cleaned_cp;
    END IF;

    IF w_public_host <> '' THEN
        IF w_public_host !~ '^[a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?(\.[a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)+$' THEN
            RAISE EXCEPTION '[1004] Worker node ''%'' has invalid public_host ''%''.', cleaned_cp, w_public_host;
        END IF;
        IF p_port_offset = 0 THEN
            RETURN 'https://' || w_public_host;
        END IF;
        eff_port := 443 + p_port_offset;
        IF eff_port < 1 OR eff_port > 65535 THEN
            RAISE EXCEPTION '[1004] Computed HTTPS port out of range for worker ''%'' (offset=%).', cleaned_cp, p_port_offset;
        END IF;
        RETURN 'https://' || w_public_host || ':' || eff_port::text;
    END IF;

    IF w_port_str ~ '^[0-9]+$' THEN
        w_port := w_port_str::int;
        eff_port := w_port + p_port_offset;
        IF w_port >= 1 AND eff_port >= 1 AND eff_port <= 65535 THEN
            RETURN 'http://127.0.0.1:' || eff_port::text;
        END IF;
    END IF;

    RAISE EXCEPTION '[1004] Worker node ''%'' lacks valid public_host and port (zero-default policy).', cleaned_cp;
END;
$_$;


--
-- Name: fn_role_allows_workflow_trigger(jsonb, text, text, text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_role_allows_workflow_trigger(p_caps jsonb, p_class_path text, p_node_id text, p_domain text) RETURNS boolean
    LANGUAGE plpgsql IMMUTABLE
    AS $_$
DECLARE
    v_cap text;
    v_pattern text;
    v_regex text;
    v_cp text := COALESCE(btrim(p_class_path), '');
    v_nid text := COALESCE(btrim(p_node_id), '');
    v_dom text := COALESCE(btrim(p_domain), '');
BEGIN
    IF p_caps IS NULL OR jsonb_typeof(p_caps) <> 'array' OR jsonb_array_length(p_caps) = 0 THEN
        RETURN false;
    END IF;

    FOR v_cap IN SELECT jsonb_array_elements_text(p_caps) LOOP
        IF v_cap IS NULL OR v_cap = '' THEN
            CONTINUE;
        END IF;
        IF v_cap IN ('*', 'all', 'workflow:*', 'workflow.*', 'dispatch:workflow:trigger', 'dispatch:workflow:trigger:*') THEN
            RETURN true;
        END IF;

        v_pattern := '';
        IF v_cap LIKE 'dispatch:workflow:trigger:%' THEN
            v_pattern := substr(v_cap, length('dispatch:workflow:trigger:') + 1);
        ELSIF v_cap LIKE 'workflow:trigger:%' THEN
            v_pattern := substr(v_cap, length('workflow:trigger:') + 1);
        ELSIF v_cap LIKE 'workflow.%' THEN
            v_pattern := substr(v_cap, length('workflow.') + 1);
        ELSIF position('.' IN v_cap) > 0
              AND v_cap NOT LIKE 'substrate.%'
              AND v_cap NOT LIKE 'state.%'
              AND v_cap NOT LIKE 'dispatch:%'
              AND v_cap NOT LIKE 'hypervisor:%'
              AND v_cap NOT LIKE 'database:%'
              AND v_cap NOT LIKE 'ekv:%'
              AND v_cap NOT LIKE 'fs:%' THEN
            v_pattern := v_cap;
        END IF;

        IF v_pattern <> '' THEN
            IF v_pattern = 'public' THEN
                IF v_dom = 'public' THEN
                    RETURN true;
                END IF;
                CONTINUE;
            END IF;
            v_regex := regexp_replace(v_pattern, '([.\\+()\[\]{}^$|])', '\\\1', 'g');
            v_regex := replace(replace(v_regex, '*', '.*'), '?', '.');
            v_regex := '^' || v_regex || '$';
            IF (v_cp <> '' AND v_cp ~ v_regex) OR (v_nid <> '' AND v_nid ~ v_regex) THEN
                RETURN true;
            END IF;
        END IF;
    END LOOP;

    RETURN false;
END;
$_$;


--
-- Name: fn_scheduled_task_room_access(text, text, text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_scheduled_task_room_access(p_room_id text, p_principal_id text, p_role_id text) RETURNS TABLE(room_exists boolean, room_type text, is_sanctuary boolean, owner_principal_id text, is_banned boolean, is_muted boolean, is_member boolean, is_moderator boolean, can_read boolean, can_create boolean)
    LANGUAGE plpgsql STABLE
    AS $$
DECLARE
    v_rid text := btrim(COALESCE(p_room_id, ''));
    v_pid text := btrim(COALESCE(p_principal_id, ''));
    v_role text := lower(btrim(COALESCE(p_role_id, '')));
    v_r record;
    v_room_type text;
    v_is_sanctuary boolean;
    v_banned boolean;
    v_muted boolean;
    v_is_member boolean;
    v_is_moderator boolean;
BEGIN
    SELECT
        r.node_id,
        r.owner_principal_id,
        r.data,
        rm.data AS mod_data
    INTO v_r
    FROM public.catalog_nodes r
    LEFT JOIN public.catalog_nodes rm ON rm.node_id = ('room_mod:' || r.node_id)
    WHERE r.kind = 'room'
      AND r.enabled = true
      AND r.node_id = v_rid
    LIMIT 1;

    IF NOT FOUND THEN
        RETURN QUERY SELECT false, ''::text, false, ''::text, false, false, false, false, false, false;
        RETURN;
    END IF;

    v_room_type := lower(COALESCE(NULLIF(btrim(v_r.data->>'type'), ''), 'private'));
    v_is_sanctuary := (v_room_type = 'sanctuary');

    v_banned := (
        COALESCE(v_r.data->'metadata'->'banned', '[]'::jsonb) @> to_jsonb(v_pid)
        OR COALESCE(v_r.mod_data->'banned', '[]'::jsonb) @> to_jsonb(v_pid)
    );
    v_muted := (
        COALESCE((v_r.data->'metadata'->>'mute_all')::boolean, false)
        OR COALESCE((v_r.mod_data->>'mute_all')::boolean, false)
        OR COALESCE(v_r.data->'metadata'->'muted', '[]'::jsonb) @> to_jsonb(v_pid)
        OR COALESCE(v_r.mod_data->'muted', '[]'::jsonb) @> to_jsonb(v_pid)
    );

    IF v_is_sanctuary THEN
        -- Strict private sanctuary isolation: only room owner (or internal system).
        v_is_member := (NOT v_banned) AND (v_r.owner_principal_id = v_pid OR v_pid = 'system');
        v_is_moderator := (NOT v_banned) AND (v_r.owner_principal_id = v_pid);
        RETURN QUERY SELECT
            true,
            v_room_type,
            true,
            v_r.owner_principal_id,
            v_banned,
            v_muted,
            v_is_member,
            v_is_moderator,
            v_is_member,
            (v_is_member AND v_role <> 'guest' AND v_pid <> 'guest' AND v_r.owner_principal_id = v_pid);
        RETURN;
    END IF;

    v_is_moderator := (NOT v_banned) AND (
        v_role = 'admin'
        OR v_pid = 'system'
        OR v_r.owner_principal_id = v_pid
        OR COALESCE(v_r.data->'metadata'->'room_roles'->>v_pid, '') IN ('owner', 'moderator')
    );

    v_is_member := (NOT v_banned) AND (
        v_is_moderator
        OR v_room_type = 'public'
        OR COALESCE(v_r.data->'invited', '[]'::jsonb) @> to_jsonb(v_pid)
        OR COALESCE(v_r.data->'metadata'->'invited', '[]'::jsonb) @> to_jsonb(v_pid)
        OR jsonb_exists(COALESCE(v_r.data->'metadata'->'room_roles', '{}'::jsonb), v_pid)
        OR COALESCE(v_r.data->>'default_persona_id', '') = v_pid
        OR EXISTS (
            SELECT 1 FROM public.room_memberships rm2
            WHERE rm2.room_id = v_r.node_id AND rm2.principal_id = v_pid
        )
    );

    RETURN QUERY SELECT
        true,
        v_room_type,
        false,
        v_r.owner_principal_id,
        v_banned,
        v_muted,
        v_is_member,
        v_is_moderator,
        v_is_member,
        (v_is_member AND v_role <> 'guest' AND v_pid <> 'guest');
END;
$$;


--
-- Name: fn_setting_value_error(jsonb); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_setting_value_error(p_data jsonb) RETURNS text
    LANGUAGE plpgsql IMMUTABLE
    AS $$
DECLARE
    v_type text  := lower(btrim(COALESCE(p_data->>'value_type', '')));
    v_val  jsonb := p_data->'value';
    v_jt   text  := jsonb_typeof(p_data->'value');
    v_num  numeric;
    v_min  numeric;
    v_max  numeric;
BEGIN
    IF p_data IS NULL OR jsonb_typeof(p_data) <> 'object' THEN
        RETURN '[1004] Setting data must be a JSON object.';
    END IF;
    IF v_type NOT IN ('string', 'integer', 'number', 'boolean', 'json') THEN
        RETURN '[1004] Setting value_type must be one of string|integer|number|boolean|json.';
    END IF;
    IF v_val IS NULL OR v_jt = 'null' THEN
        RETURN '[1004] Setting value is required (zero-default policy).';
    END IF;
    IF v_type = 'string' THEN
        IF v_jt <> 'string' THEN
            RETURN '[1004] Setting value must be a non-empty string.';
        END IF;
        IF btrim(v_val #>> '{}') = ''
           AND NOT (jsonb_typeof(p_data->'allow_empty') = 'boolean' AND (p_data->>'allow_empty')::boolean = true) THEN
            RETURN '[1004] Setting value must be a non-empty string.';
        END IF;
    END IF;
    IF v_type = 'integer' THEN
        IF v_jt <> 'number' THEN
            RETURN '[1004] Setting value must be an integer.';
        END IF;
        v_num := (v_val #>> '{}')::numeric;
        IF v_num <> trunc(v_num) THEN
            RETURN '[1004] Setting value must be an integer.';
        END IF;
    END IF;
    IF v_type = 'number' THEN
        IF v_jt <> 'number' THEN
            RETURN '[1004] Setting value must be a number.';
        END IF;
        v_num := (v_val #>> '{}')::numeric;
    END IF;
    IF v_type = 'boolean' AND v_jt <> 'boolean' THEN
        RETURN '[1004] Setting value must be a boolean.';
    END IF;
    IF v_type = 'json' AND v_jt NOT IN ('object', 'array') THEN
        RETURN '[1004] Setting value must be a JSON object or array.';
    END IF;

    IF p_data ? 'allowed_values' AND jsonb_typeof(p_data->'allowed_values') <> 'null' THEN
        IF jsonb_typeof(p_data->'allowed_values') <> 'array' OR jsonb_array_length(p_data->'allowed_values') = 0 THEN
            RETURN '[1004] allowed_values must be a non-empty array when present.';
        END IF;
        IF NOT (p_data->'allowed_values') @> jsonb_build_array(v_val) THEN
            RETURN '[1004] Setting value is not in allowed_values.';
        END IF;
    END IF;

    IF (p_data ? 'min' AND jsonb_typeof(p_data->'min') <> 'null')
       OR (p_data ? 'max' AND jsonb_typeof(p_data->'max') <> 'null') THEN
        IF v_type NOT IN ('integer', 'number') THEN
            RETURN '[1004] min/max constraints are only valid for integer/number settings.';
        END IF;
    END IF;

    IF p_data ? 'min' AND jsonb_typeof(p_data->'min') <> 'null' THEN
        IF jsonb_typeof(p_data->'min') <> 'number' THEN
            RETURN '[1004] Setting min constraint must be a number.';
        END IF;
        v_min := (p_data->>'min')::numeric;
        IF v_num < v_min THEN
            RETURN '[1004] Setting value is below min (' || v_min::text || ').';
        END IF;
    END IF;

    IF p_data ? 'max' AND jsonb_typeof(p_data->'max') <> 'null' THEN
        IF jsonb_typeof(p_data->'max') <> 'number' THEN
            RETURN '[1004] Setting max constraint must be a number.';
        END IF;
        v_max := (p_data->>'max')::numeric;
        IF v_num > v_max THEN
            RETURN '[1004] Setting value is above max (' || v_max::text || ').';
        END IF;
    END IF;

    RETURN '';
END;
$$;


--
-- Name: fn_sync_scheduled_task_artifact(text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_sync_scheduled_task_artifact(p_task_id text) RETURNS jsonb
    LANGUAGE plpgsql
    AS $$
DECLARE
    v_t public.scheduled_tasks%ROWTYPE;
    v_meta jsonb;
    v_ts_now double precision := EXTRACT(epoch FROM clock_timestamp());
BEGIN
    SELECT *
    INTO v_t
    FROM public.scheduled_tasks
    WHERE task_id = btrim(COALESCE(p_task_id, ''))
    LIMIT 1;

    IF NOT FOUND THEN
        RETURN jsonb_build_object('synced', false, 'task_id', btrim(COALESCE(p_task_id, '')));
    END IF;

    v_meta := jsonb_build_object(
        'task_id', v_t.task_id,
        'room_id', v_t.room_id,
        'owner_principal_id', v_t.owner_principal_id,
        'schedule_kind', v_t.schedule_kind,
        'run_at', CASE WHEN v_t.run_at IS NOT NULL THEN to_char(v_t.run_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"') ELSE NULL END,
        'cron_expression', v_t.cron_expression,
        'timezone', v_t.timezone,
        'workflow_class_path', v_t.workflow_class_path,
        'context_json', COALESCE(v_t.context_json, '{}'::jsonb),
        'status', v_t.status,
        'next_run_at', CASE WHEN v_t.next_run_at IS NOT NULL THEN to_char(v_t.next_run_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"') ELSE NULL END,
        'last_run_at', CASE WHEN v_t.last_run_at IS NOT NULL THEN to_char(v_t.last_run_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"') ELSE NULL END,
        'last_run_id', v_t.last_run_id,
        'last_status', v_t.last_status,
        'last_error', v_t.last_error,
        'run_count', v_t.run_count,
        'max_runs', v_t.max_runs,
        'viewer', 'scheduled_task',
        'subtype_id', 'scheduled_task'
    );

    INSERT INTO public.artifacts (
        artifact_id,
        owner_type,
        owner_id,
        class_path,
        name,
        artifact_kind,
        storage_uri,
        mime_type,
        size_bytes,
        metadata,
        created_by,
        created_at,
        updated_at
    ) VALUES (
        v_t.artifact_id,
        'room',
        v_t.room_id,
        'system.scheduled_task',
        v_t.title,
        'scheduled_task',
        'db://scheduled_tasks/' || v_t.task_id,
        'application/json',
        octet_length(COALESCE(v_t.context_json, '{}'::jsonb)::text),
        v_meta,
        v_t.created_by,
        EXTRACT(epoch FROM v_t.created_at),
        COALESCE(EXTRACT(epoch FROM v_t.updated_at), v_ts_now)
    )
    ON CONFLICT (artifact_id) DO UPDATE SET
        owner_type = EXCLUDED.owner_type,
        owner_id = EXCLUDED.owner_id,
        class_path = EXCLUDED.class_path,
        name = EXCLUDED.name,
        artifact_kind = EXCLUDED.artifact_kind,
        storage_uri = EXCLUDED.storage_uri,
        mime_type = EXCLUDED.mime_type,
        size_bytes = EXCLUDED.size_bytes,
        metadata = EXCLUDED.metadata,
        updated_at = EXCLUDED.updated_at;

    RETURN jsonb_build_object(
        'synced', true,
        'task_id', v_t.task_id,
        'artifact_id', v_t.artifact_id,
        'room_id', v_t.room_id,
        'status', v_t.status
    );
END;
$$;


--
-- Name: fn_validate_mode_override(text, text, jsonb); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_validate_mode_override(p_target_cp text, p_field_name text, p_value jsonb) RETURNS text
    LANGUAGE plpgsql STABLE
    AS $$
DECLARE
    v_cp text := btrim(COALESCE(p_target_cp, ''));
    v_field text := btrim(COALESCE(p_field_name, ''));
    v_tgt public.catalog_nodes%ROWTYPE;
    v_str text;
    v_err text;
    v_seen text[] := '{}'::text[];
    v_elem jsonb;
    v_elem_str text;
    v_matched_prof text;
    v_matched_task text;
BEGIN
    IF v_cp = '' OR v_field = '' OR p_value IS NULL THEN
        RETURN '[1004] Mode override requires non-empty target_class_path, field_name, and override_value.';
    END IF;

    SELECT * INTO v_tgt
    FROM public.catalog_nodes
    WHERE class_path = v_cp
    LIMIT 1;
    IF NOT FOUND THEN
        RETURN '[1004] Override target not found in catalog_nodes: ' || v_cp;
    END IF;

    IF v_tgt.pack_seal IS NOT NULL OR public.fn_is_sealed_node(v_tgt.class_path) THEN
        IF v_tgt.kind <> 'workflow' OR v_field NOT IN ('enabled', 'cron_expression') THEN
            RETURN '[1005] Sealed commercial pack node only allows workflow enabled/cron_expression mode overrides: ' || v_cp;
        END IF;
    END IF;

    IF v_tgt.kind = 'setting' THEN
        IF v_field <> 'value' THEN
            RETURN '[1004] Setting overrides only support field_name=''value'' (got ''' || v_field || ''').';
        END IF;
        IF v_tgt.class_path = 'system.default.setting' OR v_tgt.class_path LIKE 'identity.user.%' THEN
            RETURN '[1004] Setting cannot be overridden by operating modes: ' || v_cp;
        END IF;
        IF v_tgt.class_path = ANY(ARRAY[
            'system.mode_auto_enabled',
            'system.mode_timezone',
            'system.mode_idle_minutes',
            'system.mode_override'
        ]) THEN
            RETURN '[1004] Core mode-control setting cannot be overridden by a mode: ' || v_cp;
        END IF;
        IF v_tgt.enabled IS NOT TRUE THEN
            RETURN '[1004] Cannot override disabled setting: ' || v_cp;
        END IF;
        IF v_tgt.is_locked IS TRUE THEN
            RETURN '[1005] Locked setting cannot be overridden: ' || v_cp;
        END IF;
        v_err := public.fn_setting_value_error(jsonb_set(v_tgt.data, '{value}', p_value, true));
        IF v_err <> '' THEN
            RETURN v_cp || ': ' || v_err;
        END IF;
        RETURN '';

    ELSIF v_tgt.kind = 'workflow' THEN
        IF v_field = 'cron_expression' THEN
            IF NOT ('cron' = ANY(v_tgt.allowed_surfaces)) THEN
                RETURN '[1004] Workflow is not on cron surface: ' || v_cp;
            END IF;
            IF jsonb_typeof(p_value) <> 'string' THEN
                RETURN '[1004] cron_expression override must be a string (cron expression or ''paused'') for ' || v_cp;
            END IF;
            v_str := btrim(p_value #>> '{}');
            IF lower(v_str) = 'paused' THEN
                RETURN '';
            END IF;
            IF NOT public.fn_is_valid_cron_expr(v_str) THEN
                RETURN '[1004] Invalid 5-field cron expression ''' || COALESCE(v_str, '') || ''' for ' || v_cp;
            END IF;
            RETURN '';
        ELSIF v_field = 'enabled' THEN
            IF v_tgt.is_locked IS TRUE AND v_tgt.pack_seal IS NULL AND NOT public.fn_is_sealed_node(v_tgt.class_path) THEN
                RETURN '[1005] Locked workflow cannot have enabled overridden: ' || v_cp;
            END IF;
            IF v_tgt.class_path LIKE 'system.mode.%'
               OR v_tgt.class_path LIKE 'system.class.%'
               OR v_tgt.class_path LIKE 'system.package.%'
               OR v_tgt.class_path = 'identity.cache.hydrate' THEN
                RETURN '[1004] Core control-plane workflow cannot be disabled by a mode: ' || v_cp;
            END IF;
            IF jsonb_typeof(p_value) <> 'boolean' THEN
                RETURN '[1004] enabled override for workflow must be boolean: ' || v_cp;
            END IF;
            RETURN '';
        ELSE
            RETURN '[1004] Workflow overrides only support field_name IN (''cron_expression'', ''enabled'') (got ''' || v_field || ''').';
        END IF;

    ELSIF v_tgt.kind = 'workpool' THEN
        IF v_tgt.enabled IS NOT TRUE THEN
            RETURN '[1004] Cannot override disabled workpool: ' || v_cp;
        END IF;
        IF v_field = 'strategy' THEN
            IF jsonb_typeof(p_value) <> 'string' THEN
                RETURN '[1004] Workpool strategy override must be a string: ' || v_cp;
            END IF;
            v_str := lower(btrim(p_value #>> '{}'));
            IF v_str NOT IN ('priority_fallback', 'round_robin', 'least_busy') THEN
                RETURN '[1004] Unsupported workpool strategy ''' || COALESCE(v_str, '') || ''' for ' || v_cp;
            END IF;
            RETURN '';
        ELSIF v_field = 'members' THEN
            IF jsonb_typeof(p_value) <> 'array' OR jsonb_array_length(p_value) = 0 THEN
                RETURN '[1004] Workpool members override must be a non-empty JSON array: ' || v_cp;
            END IF;
            FOR v_elem IN SELECT elem FROM jsonb_array_elements(p_value) AS elem LOOP
                IF jsonb_typeof(v_elem) <> 'string' THEN
                    RETURN '[1004] Workpool members entries must be strings: ' || v_cp;
                END IF;
                v_elem_str := btrim(v_elem #>> '{}');
                IF v_elem_str = '' THEN
                    RETURN '[1004] Blank member in workpool members override: ' || v_cp;
                END IF;
                IF v_elem_str LIKE 'cognition.workpool.%' OR left(v_elem_str, 9) = 'workpool_' THEN
                    RETURN '[1004] Nested workpools are not allowed in members override: ' || v_elem_str;
                END IF;
                SELECT cp.node_id, lower(btrim(COALESCE(cp.data->>'task', '')))
                INTO v_matched_prof, v_matched_task
                FROM public.v_cognitive_profiles_resolved cp
                WHERE cp.enabled = true
                  AND (cp.node_id = v_elem_str OR cp.class_path = v_elem_str OR cp.class_path = 'cognition.profile.' || v_elem_str)
                LIMIT 1;
                IF v_matched_prof IS NULL THEN
                    RETURN '[1004] Workpool member profile not found or disabled: ' || v_elem_str;
                END IF;
                IF COALESCE(v_matched_task, '') <> 'text_to_text' THEN
                    RETURN '[1004] Workpool member must be task=''text_to_text'': ' || v_elem_str;
                END IF;
                IF v_matched_prof = ANY(v_seen) THEN
                    RETURN '[1004] Duplicate workpool member in override: ' || v_matched_prof;
                END IF;
                v_seen := array_append(v_seen, v_matched_prof);
            END LOOP;
            RETURN '';
        ELSE
            RETURN '[1004] Workpool overrides only support field_name IN (''strategy'', ''members'') (got ''' || v_field || ''').';
        END IF;

    ELSIF v_tgt.kind = 'persona' THEN
        IF v_tgt.class_path = 'identity.system.instance' THEN
            RETURN '[1004] System identity cannot be overridden by operating modes: ' || v_cp;
        END IF;
        IF v_field = 'cognitive_profile_id' THEN
            IF jsonb_typeof(p_value) <> 'string' OR btrim(p_value #>> '{}') = '' THEN
                RETURN '[1004] Persona cognitive_profile_id override must be a non-empty string: ' || v_cp;
            END IF;
            v_str := btrim(p_value #>> '{}');
            IF NOT EXISTS (
                SELECT 1 FROM public.catalog_nodes w
                WHERE w.kind = 'workpool' AND w.enabled = true
                  AND (w.node_id = v_str OR w.class_path = v_str OR w.data->>'pool_id' = v_str OR w.class_path = 'cognition.workpool.' || v_str)
                UNION ALL
                SELECT 1 FROM public.v_cognitive_profiles_resolved cp
                WHERE cp.enabled = true
                  AND lower(btrim(COALESCE(cp.data->>'task', ''))) = 'text_to_text'
                  AND (cp.node_id = v_str OR cp.class_path = v_str OR cp.class_path = 'cognition.profile.' || v_str)
            ) THEN
                RETURN '[1004] Persona override target ''' || v_str || ''' is not an enabled workpool or text_to_text profile.';
            END IF;
            RETURN '';
        ELSIF v_field = 'enabled' THEN
            IF v_tgt.is_locked IS TRUE THEN
                RETURN '[1005] Locked persona cannot have enabled overridden: ' || v_cp;
            END IF;
            IF jsonb_typeof(p_value) <> 'boolean' THEN
                RETURN '[1004] Persona enabled override must be boolean: ' || v_cp;
            END IF;
            RETURN '';
        ELSE
            RETURN '[1004] Persona overrides only support field_name IN (''cognitive_profile_id'', ''enabled'') (got ''' || v_field || ''').';
        END IF;

    ELSIF v_tgt.kind = 'cognitive_engine' THEN
        IF v_tgt.class_path = 'system.default.cognitive_engine' THEN
            RETURN '[1004] Template cognitive_engine cannot be overridden: ' || v_cp;
        END IF;
        IF v_tgt.enabled IS NOT TRUE THEN
            RETURN '[1004] Cannot override disabled cognitive_engine: ' || v_cp;
        END IF;
        IF lower(COALESCE(v_tgt.data->>'backend', '')) NOT IN ('vllm', 'llama_cpp', 'cpu_onnx') THEN
            RETURN '[1004] Desired state override is only supported for local container backends (vllm, llama_cpp, cpu_onnx): ' || v_cp;
        END IF;
        IF v_field <> 'desired_state' THEN
            RETURN '[1004] Cognitive engine overrides only support field_name=''desired_state'' (got ''' || v_field || ''').';
        END IF;
        IF jsonb_typeof(p_value) <> 'string' OR lower(btrim(p_value #>> '{}')) NOT IN ('loaded', 'unloaded') THEN
            RETURN '[1004] Cognitive engine desired_state override must be ''loaded'' or ''unloaded'': ' || v_cp;
        END IF;
        RETURN '';

    ELSE
        RETURN '[1004] Unsupported override target_kind ''' || COALESCE(v_tgt.kind, '') || ''' for ' || v_cp;
    END IF;
END;
$$;


--
-- Name: fn_workflows_version_after(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_workflows_version_after() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE
    resolved_new_cp text;
BEGIN
    resolved_new_cp := COALESCE(
        NULLIF(NEW.class_path, ''),
        COALESCE(NEW.domain, 'system') || '.' || COALESCE(NEW.category, 'core') || '.' || COALESCE(NEW.tag, NEW.workflow_id)
    );

    INSERT INTO workflow_revisions (
        workflow_id, class_path, version_num, name, tier, step_count, snapshot_json, created_at
    ) VALUES (
        NEW.workflow_id,
        resolved_new_cp,
        COALESCE(NEW.version_num, 1),
        COALESCE(NEW.name, NEW.workflow_id),
        COALESCE(NEW.tier, 'primitive'),
        CASE WHEN jsonb_typeof(NEW.steps_json) = 'array' THEN jsonb_array_length(NEW.steps_json) ELSE 0 END,
        to_jsonb(NEW),
        EXTRACT(EPOCH FROM NOW())
    )
    ON CONFLICT (workflow_id, version_num) DO UPDATE SET
        class_path = EXCLUDED.class_path,
        name = EXCLUDED.name,
        tier = EXCLUDED.tier,
        step_count = EXCLUDED.step_count,
        snapshot_json = EXCLUDED.snapshot_json,
        created_at = EXCLUDED.created_at;

    RETURN NULL;
END;
$$;


--
-- Name: fn_workflows_version_audit(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_workflows_version_audit() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE
    old_clean jsonb;
    new_clean jsonb;
    next_ver integer;
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.version_num IS NULL OR NEW.version_num < 1 THEN
            NEW.version_num := 1;
        END IF;
        INSERT INTO workflow_revisions (
            workflow_id, class_path, version_num, name, tier, step_count, snapshot_json, created_at
        ) VALUES (
            NEW.workflow_id,
            COALESCE(NULLIF(NEW.class_path, ''), NEW.domain || '.' || NEW.category || '.' || NEW.tag),
            NEW.version_num,
            COALESCE(NEW.name, NEW.workflow_id),
            COALESCE(NEW.tier, 'primitive'),
            CASE WHEN jsonb_typeof(NEW.steps_json) = 'array' THEN jsonb_array_length(NEW.steps_json) ELSE 0 END,
            to_jsonb(NEW),
            EXTRACT(EPOCH FROM NOW())
        )
        ON CONFLICT (workflow_id, version_num) DO UPDATE SET
            class_path = EXCLUDED.class_path,
            name = EXCLUDED.name,
            tier = EXCLUDED.tier,
            step_count = EXCLUDED.step_count,
            snapshot_json = EXCLUDED.snapshot_json,
            created_at = EXCLUDED.created_at;
        RETURN NEW;

    ELSIF TG_OP = 'UPDATE' THEN
        -- Ensure OLD version is recorded in workflow_revisions before mutating
        INSERT INTO workflow_revisions (
            workflow_id, class_path, version_num, name, tier, step_count, snapshot_json, created_at
        ) VALUES (
            OLD.workflow_id,
            COALESCE(NULLIF(OLD.class_path, ''), OLD.domain || '.' || OLD.category || '.' || OLD.tag),
            COALESCE(OLD.version_num, 1),
            COALESCE(OLD.name, OLD.workflow_id),
            COALESCE(OLD.tier, 'primitive'),
            CASE WHEN jsonb_typeof(OLD.steps_json) = 'array' THEN jsonb_array_length(OLD.steps_json) ELSE 0 END,
            to_jsonb(OLD),
            EXTRACT(EPOCH FROM NOW())
        )
        ON CONFLICT (workflow_id, version_num) DO NOTHING;

        -- Compare functional definition (ignore lock/enabled/version_num metadata toggles)
        old_clean := to_jsonb(OLD) - 'version_num' - 'is_locked' - 'enabled' - 'updated_at';
        new_clean := to_jsonb(NEW) - 'version_num' - 'is_locked' - 'enabled' - 'updated_at';

        IF new_clean IS DISTINCT FROM old_clean THEN
            SELECT COALESCE(MAX(version_num), COALESCE(OLD.version_num, 1)) + 1
            INTO next_ver
            FROM workflow_revisions
            WHERE workflow_id = NEW.workflow_id;

            NEW.version_num := next_ver;

            INSERT INTO workflow_revisions (
                workflow_id, class_path, version_num, name, tier, step_count, snapshot_json, created_at
            ) VALUES (
                NEW.workflow_id,
                COALESCE(NULLIF(NEW.class_path, ''), NEW.domain || '.' || NEW.category || '.' || NEW.tag),
                NEW.version_num,
                COALESCE(NEW.name, NEW.workflow_id),
                COALESCE(NEW.tier, 'primitive'),
                CASE WHEN jsonb_typeof(NEW.steps_json) = 'array' THEN jsonb_array_length(NEW.steps_json) ELSE 0 END,
                to_jsonb(NEW),
                EXTRACT(EPOCH FROM NOW())
            )
            ON CONFLICT (workflow_id, version_num) DO UPDATE SET
                class_path = EXCLUDED.class_path,
                name = EXCLUDED.name,
                tier = EXCLUDED.tier,
                step_count = EXCLUDED.step_count,
                snapshot_json = EXCLUDED.snapshot_json,
                created_at = EXCLUDED.created_at;
        ELSE
            -- Non-functional toggle (e.g. is_locked): keep version_num and sync snapshot
            NEW.version_num := COALESCE(OLD.version_num, 1);
            UPDATE workflow_revisions
            SET snapshot_json = to_jsonb(NEW)
            WHERE workflow_id = NEW.workflow_id AND version_num = NEW.version_num;
        END IF;
        RETURN NEW;

    ELSIF TG_OP = 'DELETE' THEN
        INSERT INTO workflow_revisions (
            workflow_id, class_path, version_num, name, tier, step_count, snapshot_json, created_at
        ) VALUES (
            OLD.workflow_id,
            COALESCE(NULLIF(OLD.class_path, ''), OLD.domain || '.' || OLD.category || '.' || OLD.tag),
            COALESCE(OLD.version_num, 1),
            COALESCE(OLD.name, OLD.workflow_id),
            COALESCE(OLD.tier, 'primitive'),
            CASE WHEN jsonb_typeof(OLD.steps_json) = 'array' THEN jsonb_array_length(OLD.steps_json) ELSE 0 END,
            to_jsonb(OLD),
            EXTRACT(EPOCH FROM NOW())
        )
        ON CONFLICT (workflow_id, version_num) DO NOTHING;
        RETURN OLD;
    END IF;
    RETURN NULL;
END;
$$;


--
-- Name: fn_workflows_version_before(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.fn_workflows_version_before() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE
    old_clean jsonb;
    new_clean jsonb;
    next_ver integer;
    resolved_old_cp text;
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.version_num IS NULL OR NEW.version_num < 1 THEN
            NEW.version_num := 1;
        END IF;
        -- Do NOT write to workflow_revisions in BEFORE INSERT because ON CONFLICT DO UPDATE fires BEFORE INSERT first!
        RETURN NEW;

    ELSIF TG_OP = 'UPDATE' THEN
        resolved_old_cp := COALESCE(
            NULLIF(OLD.class_path, ''),
            NULLIF(NEW.class_path, ''),
            COALESCE(OLD.domain, 'system') || '.' || COALESCE(OLD.category, 'core') || '.' || COALESCE(OLD.tag, OLD.workflow_id)
        );

        -- Archive OLD state with DO NOTHING so an existing v1/v2 snapshot can NEVER be overwritten
        INSERT INTO workflow_revisions (
            workflow_id, class_path, version_num, name, tier, step_count, snapshot_json, created_at
        ) VALUES (
            OLD.workflow_id,
            resolved_old_cp,
            COALESCE(OLD.version_num, 1),
            COALESCE(OLD.name, OLD.workflow_id),
            COALESCE(OLD.tier, 'primitive'),
            CASE WHEN jsonb_typeof(OLD.steps_json) = 'array' THEN jsonb_array_length(OLD.steps_json) ELSE 0 END,
            to_jsonb(OLD),
            EXTRACT(EPOCH FROM NOW())
        )
        ON CONFLICT (workflow_id, version_num) DO NOTHING;

        old_clean := to_jsonb(OLD) - 'version_num' - 'is_locked' - 'enabled' - 'updated_at';
        new_clean := to_jsonb(NEW) - 'version_num' - 'is_locked' - 'enabled' - 'updated_at';

        IF new_clean IS DISTINCT FROM old_clean THEN
            SELECT COALESCE(MAX(version_num), COALESCE(OLD.version_num, 1)) + 1
            INTO next_ver
            FROM workflow_revisions
            WHERE workflow_id = NEW.workflow_id;
            NEW.version_num := next_ver;
        ELSE
            NEW.version_num := COALESCE(OLD.version_num, 1);
        END IF;
        RETURN NEW;

    ELSIF TG_OP = 'DELETE' THEN
        resolved_old_cp := COALESCE(
            NULLIF(OLD.class_path, ''),
            COALESCE(OLD.domain, 'system') || '.' || COALESCE(OLD.category, 'core') || '.' || COALESCE(OLD.tag, OLD.workflow_id)
        );
        INSERT INTO workflow_revisions (
            workflow_id, class_path, version_num, name, tier, step_count, snapshot_json, created_at
        ) VALUES (
            OLD.workflow_id,
            resolved_old_cp,
            COALESCE(OLD.version_num, 1),
            COALESCE(OLD.name, OLD.workflow_id),
            COALESCE(OLD.tier, 'primitive'),
            CASE WHEN jsonb_typeof(OLD.steps_json) = 'array' THEN jsonb_array_length(OLD.steps_json) ELSE 0 END,
            to_jsonb(OLD),
            EXTRACT(EPOCH FROM NOW())
        )
        ON CONFLICT (workflow_id, version_num) DO NOTHING;
        RETURN OLD;
    END IF;
    RETURN NULL;
END;
$$;


--
-- Name: sync_catalog_edges_fn(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.sync_catalog_edges_fn() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE
    v_surf text;
    v_cap text;
    v_step jsonb;
    v_substep jsonb;
    v_step_type text;
    v_target_wf text;
    v_resolved_wf text;
    v_substrate text;
    v_action text;
    v_dom_slug text;
    v_role_id text;
    v_prof_id text;
    v_eng_id text;
    v_eng_cp text;
    v_btn jsonb;
BEGIN
    INSERT INTO public.catalog_revisions (class_path, kind, version_num, title, snapshot_json, created_at)
    VALUES (
        NEW.class_path,
        NEW.kind,
        NEW.version_num,
        NEW.title,
        to_jsonb(NEW) || CASE
            WHEN NEW.kind = 'workflow' THEN jsonb_build_object(
                'workflow_id', NEW.node_id,
                'name', NEW.title,
                'steps_json', NEW.data->'steps',
                'category', NEW.data->>'category',
                'tag', NEW.data->>'tag',
                'event_channel', NEW.data->>'event_channel',
                'cron_expression', NEW.data->>'cron_expression'
            )
            ELSE '{}'::jsonb
        END,
        EXTRACT(EPOCH FROM NOW())
    )
    ON CONFLICT (class_path, version_num) DO UPDATE
    SET title = EXCLUDED.title,
        snapshot_json = EXCLUDED.snapshot_json,
        created_at = EXCLUDED.created_at;

    DELETE FROM public.catalog_edges
    WHERE source_class_path = NEW.class_path
      AND rel_type IN (
          'calls_workflow', 'dispatches_substrate', 'exposes_surface',
          'has_role', 'uses_profile', 'uses_engine', 'requires_capability', 'inherits_from'
      );

    IF NEW.enabled IS TRUE THEN
    -- 3a. exposes_surface edges
    IF NEW.kind = 'workflow' AND NEW.allowed_surfaces IS NOT NULL THEN
        FOREACH v_surf IN ARRAY NEW.allowed_surfaces LOOP
            IF v_surf IS NOT NULL AND v_surf != '' THEN
                INSERT INTO public.catalog_edges (source_class_path, rel_type, target_class_path, metadata)
                VALUES (NEW.class_path, 'exposes_surface', 'surface.' || v_surf, '{}'::jsonb)
                ON CONFLICT (source_class_path, rel_type, target_class_path) DO NOTHING;
            END IF;
        END LOOP;
    END IF;

    -- 3b. workflow step dependencies
    IF NEW.kind = 'workflow' AND jsonb_typeof(NEW.data->'steps') = 'array' THEN
        FOR v_step IN SELECT jsonb_array_elements(NEW.data->'steps') LOOP
            v_step_type := v_step->>'type';

            IF v_step_type = 'workflow_call' THEN
                v_target_wf := COALESCE(NULLIF(v_step->>'class_path', ''), NULLIF(v_step->>'tag_or_id', ''), NULLIF(v_step->>'workflow_id', ''));
                IF v_target_wf IS NOT NULL AND position('{' in v_target_wf) = 0 THEN
                    SELECT class_path INTO v_resolved_wf
                    FROM public.catalog_nodes
                    WHERE kind = 'workflow'
                      AND (class_path = v_target_wf OR node_id = v_target_wf OR jsonb_exists(data->'aliases', v_target_wf))
                    LIMIT 1;
                    IF v_resolved_wf IS NOT NULL THEN
                        INSERT INTO public.catalog_edges (source_class_path, rel_type, target_class_path, metadata)
                        VALUES (NEW.class_path, 'calls_workflow', v_resolved_wf, jsonb_build_object('step_id', v_step->>'id'))
                        ON CONFLICT (source_class_path, rel_type, target_class_path) DO NOTHING;
                    END IF;
                END IF;
            END IF;

            IF v_step_type = 'service_dispatch' THEN
                v_substrate := COALESCE(NULLIF(v_step->>'substrate', ''), '');
                v_action := COALESCE(NULLIF(v_step->>'action', ''), '');
                IF v_substrate = '' AND position('.' in v_action) > 0 THEN
                    v_substrate := split_part(v_action, '.', 1);
                END IF;
                IF v_substrate != '' AND position('{' in v_substrate) = 0 THEN
                    INSERT INTO public.catalog_edges (source_class_path, rel_type, target_class_path, metadata)
                    VALUES (
                        NEW.class_path,
                        'dispatches_substrate',
                        'substrate.' || v_substrate,
                        jsonb_build_object('step_id', v_step->>'id', 'action', v_action)
                    )
                    ON CONFLICT (source_class_path, rel_type, target_class_path) DO NOTHING;
                END IF;

                IF (v_substrate = 'workflow' AND v_action = 'trigger_run') THEN
                    v_target_wf := COALESCE(NULLIF(v_step->'params'->>'tag_or_id', ''), NULLIF(v_step->'params'->>'class_path', ''));
                    IF v_target_wf IS NOT NULL AND position('{' in v_target_wf) = 0 THEN
                        SELECT class_path INTO v_resolved_wf
                        FROM public.catalog_nodes
                        WHERE kind = 'workflow'
                          AND (class_path = v_target_wf OR node_id = v_target_wf OR jsonb_exists(data->'aliases', v_target_wf))
                        LIMIT 1;
                        IF v_resolved_wf IS NOT NULL THEN
                            INSERT INTO public.catalog_edges (source_class_path, rel_type, target_class_path, metadata)
                            VALUES (NEW.class_path, 'calls_workflow', v_resolved_wf, jsonb_build_object('step_id', v_step->>'id'))
                            ON CONFLICT (source_class_path, rel_type, target_class_path) DO NOTHING;
                        END IF;
                    END IF;
                END IF;
            END IF;

            IF v_step_type = 'loop' AND jsonb_typeof(v_step->'steps') = 'array' THEN
                FOR v_substep IN SELECT jsonb_array_elements(v_step->'steps') LOOP
                    IF v_substep->>'type' = 'workflow_call' THEN
                        v_target_wf := COALESCE(NULLIF(v_substep->>'class_path', ''), NULLIF(v_substep->>'tag_or_id', ''), NULLIF(v_substep->>'workflow_id', ''));
                        IF v_target_wf IS NOT NULL AND position('{' in v_target_wf) = 0 THEN
                            SELECT class_path INTO v_resolved_wf
                            FROM public.catalog_nodes
                            WHERE kind = 'workflow'
                              AND (class_path = v_target_wf OR node_id = v_target_wf OR jsonb_exists(data->'aliases', v_target_wf))
                            LIMIT 1;
                            IF v_resolved_wf IS NOT NULL THEN
                                INSERT INTO public.catalog_edges (source_class_path, rel_type, target_class_path, metadata)
                                VALUES (NEW.class_path, 'calls_workflow', v_resolved_wf, jsonb_build_object('step_id', v_substep->>'id'))
                                ON CONFLICT (source_class_path, rel_type, target_class_path) DO NOTHING;
                            END IF;
                        END IF;
                    END IF;
                END LOOP;
            END IF;
        END LOOP;
    END IF;

    -- 3c. persona / user -> has_role & uses_profile
    IF NEW.kind IN ('persona', 'user') THEN
        v_role_id := COALESCE(NULLIF(NEW.data->>'role', ''), '');
        IF v_role_id != '' THEN
            INSERT INTO public.catalog_edges (source_class_path, rel_type, target_class_path, metadata)
            VALUES (NEW.class_path, 'has_role', 'identity.role.' || v_role_id, '{}'::jsonb)
            ON CONFLICT (source_class_path, rel_type, target_class_path) DO NOTHING;
        END IF;
        v_prof_id := COALESCE(NULLIF(NEW.data->>'cognitive_profile_id', ''), '');
        IF v_prof_id != '' THEN
            INSERT INTO public.catalog_edges (source_class_path, rel_type, target_class_path, metadata)
            VALUES (NEW.class_path, 'uses_profile', 'cognition.profile.' || v_prof_id, '{}'::jsonb)
            ON CONFLICT (source_class_path, rel_type, target_class_path) DO NOTHING;
        END IF;
    END IF;

    -- 3d. role -> requires_capability
    IF NEW.kind = 'role' AND jsonb_typeof(NEW.data->'capabilities') = 'array' THEN
        FOR v_cap IN SELECT jsonb_array_elements_text(NEW.data->'capabilities') LOOP
            IF v_cap IS NOT NULL AND v_cap != '' THEN
                INSERT INTO public.catalog_edges (source_class_path, rel_type, target_class_path, metadata)
                VALUES (NEW.class_path, 'requires_capability', v_cap, '{}'::jsonb)
                ON CONFLICT (source_class_path, rel_type, target_class_path) DO NOTHING;
            END IF;
        END LOOP;
    END IF;

    -- 3e. entity / class config_workflow -> calls_workflow
    IF NEW.kind IN ('entity', 'class') AND COALESCE(NEW.data->>'config_workflow', '') != '' THEN
        SELECT class_path INTO v_resolved_wf
        FROM public.catalog_nodes
        WHERE kind = 'workflow'
          AND (class_path = NEW.data->>'config_workflow' OR node_id = NEW.data->>'config_workflow')
        LIMIT 1;
        IF v_resolved_wf IS NOT NULL THEN
            INSERT INTO public.catalog_edges (source_class_path, rel_type, target_class_path, metadata)
            VALUES (NEW.class_path, 'calls_workflow', v_resolved_wf, '{"via": "config_workflow"}'::jsonb)
            ON CONFLICT (source_class_path, rel_type, target_class_path) DO NOTHING;
        END IF;
    END IF;

    -- 3f. artifact contract create_workflow & custom_buttons[*].workflow -> calls_workflow
    IF NEW.kind = 'artifact' THEN
        v_target_wf := COALESCE(NULLIF(NEW.data->>'create_workflow', ''), '');
        IF v_target_wf != '' THEN
            SELECT class_path INTO v_resolved_wf
            FROM public.catalog_nodes
            WHERE kind = 'workflow'
              AND (class_path = v_target_wf OR node_id = v_target_wf OR jsonb_exists(data->'aliases', v_target_wf))
            LIMIT 1;
            IF v_resolved_wf IS NOT NULL THEN
                INSERT INTO public.catalog_edges (source_class_path, rel_type, target_class_path, metadata)
                VALUES (NEW.class_path, 'calls_workflow', v_resolved_wf, '{"role": "create_workflow"}'::jsonb)
                ON CONFLICT (source_class_path, rel_type, target_class_path) DO NOTHING;
            END IF;
        END IF;

        IF jsonb_typeof(NEW.data->'custom_buttons') = 'array' THEN
            FOR v_btn IN SELECT jsonb_array_elements(NEW.data->'custom_buttons') LOOP
                v_target_wf := COALESCE(NULLIF(v_btn->>'workflow', ''), '');
                IF v_target_wf != '' THEN
                    SELECT class_path INTO v_resolved_wf
                    FROM public.catalog_nodes
                    WHERE kind = 'workflow'
                      AND (class_path = v_target_wf OR node_id = v_target_wf OR jsonb_exists(data->'aliases', v_target_wf))
                    LIMIT 1;
                    IF v_resolved_wf IS NOT NULL THEN
                        INSERT INTO public.catalog_edges (source_class_path, rel_type, target_class_path, metadata)
                        VALUES (
                            NEW.class_path,
                            'calls_workflow',
                            v_resolved_wf,
                            jsonb_build_object('button_id', COALESCE(v_btn->>'id', ''))
                        )
                        ON CONFLICT (source_class_path, rel_type, target_class_path) DO NOTHING;
                    END IF;
                END IF;
            END LOOP;
        END IF;
    END IF;

    -- 3g. Hierarchical cross-domain inheritance (data->>'extends' -> inherits_from)
    IF COALESCE(NULLIF(NEW.data->>'extends', ''), '') != '' THEN
        INSERT INTO public.catalog_edges (source_class_path, rel_type, target_class_path, metadata)
        VALUES (NEW.class_path, 'inherits_from', NEW.data->>'extends', '{}'::jsonb)
        ON CONFLICT (source_class_path, rel_type, target_class_path) DO NOTHING;
    END IF;

    -- 3h. endpoint target_workflow -> calls_workflow
    IF NEW.kind = 'endpoint' THEN
        v_target_wf := COALESCE(NULLIF(trim(NEW.data->>'target_workflow'), ''), '');
        IF v_target_wf != '' AND v_target_wf != '*' AND position('{' in v_target_wf) = 0 THEN
            SELECT class_path INTO v_resolved_wf
            FROM public.catalog_nodes
            WHERE kind = 'workflow'
              AND (class_path = v_target_wf OR node_id = v_target_wf OR jsonb_exists(data->'aliases', v_target_wf))
            LIMIT 1;
            INSERT INTO public.catalog_edges (source_class_path, rel_type, target_class_path, metadata)
            VALUES (
                NEW.class_path,
                'calls_workflow',
                COALESCE(v_resolved_wf, v_target_wf),
                '{"via": "target_workflow"}'::jsonb
            )
            ON CONFLICT (source_class_path, rel_type, target_class_path) DO NOTHING;
        END IF;
    END IF;

    -- 3i. cognitive_profile -> uses_engine
    IF NEW.kind = 'cognitive_profile' THEN
        v_eng_id := COALESCE(NULLIF(btrim(NEW.data->>'engine_id'), ''), '');
        IF v_eng_id != '' THEN
            v_eng_cp := CASE WHEN left(v_eng_id, 17) = 'cognition.engine.' THEN v_eng_id ELSE 'cognition.engine.' || v_eng_id END;
            INSERT INTO public.catalog_edges (source_class_path, rel_type, target_class_path, metadata)
            VALUES (NEW.class_path, 'uses_engine', v_eng_cp, '{}'::jsonb)
            ON CONFLICT (source_class_path, rel_type, target_class_path) DO NOTHING;
        END IF;
    END IF;

    -- 3j. report data_workflow -> calls_workflow
    IF NEW.kind = 'report' THEN
        v_target_wf := COALESCE(NULLIF(btrim(NEW.data->>'data_workflow'), ''), '');
        IF v_target_wf != '' AND position('{' in v_target_wf) = 0 THEN
            SELECT class_path INTO v_resolved_wf
            FROM public.catalog_nodes
            WHERE kind = 'workflow'
              AND (class_path = v_target_wf OR node_id = v_target_wf OR jsonb_exists(data->'aliases', v_target_wf))
            LIMIT 1;
            IF v_resolved_wf IS NOT NULL THEN
                INSERT INTO public.catalog_edges (source_class_path, rel_type, target_class_path, metadata)
                VALUES (NEW.class_path, 'calls_workflow', v_resolved_wf, '{"via": "data_workflow"}'::jsonb)
                ON CONFLICT (source_class_path, rel_type, target_class_path) DO NOTHING;
            END IF;
        END IF;
    END IF;

    END IF;

    RETURN NEW;
END;
$$;


--
-- Name: test_dummy(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE OR REPLACE FUNCTION public.test_dummy() RETURNS integer
    LANGUAGE plpgsql
    AS $$
    BEGIN
        RETURN 42;
    END;
    $$;


SET default_tablespace = '';

SET default_table_access_method = heap;

--
-- Name: artifacts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE IF NOT EXISTS public.artifacts (
    artifact_id text NOT NULL,
    owner_type text NOT NULL,
    owner_id text NOT NULL,
    class_path text NOT NULL,
    name text NOT NULL,
    artifact_kind text NOT NULL,
    storage_uri text NOT NULL,
    mime_type text DEFAULT 'application/octet-stream'::text NOT NULL,
    size_bytes bigint DEFAULT 0 NOT NULL,
    metadata jsonb DEFAULT '{}'::jsonb NOT NULL,
    created_by text NOT NULL,
    created_at double precision DEFAULT EXTRACT(epoch FROM now()) NOT NULL,
    updated_at double precision DEFAULT EXTRACT(epoch FROM now()) NOT NULL,
    CONSTRAINT artifacts_owner_type_check CHECK ((owner_type = ANY (ARRAY['principal'::text, 'room'::text])))
);


--
-- Name: audit_ledger; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE IF NOT EXISTS public.audit_ledger (
    entry_id text NOT NULL,
    "timestamp" double precision DEFAULT EXTRACT(epoch FROM clock_timestamp()) NOT NULL,
    actor_principal_id text NOT NULL,
    action text NOT NULL,
    resource text,
    payload jsonb,
    prev_hash character(64),
    entry_hash character(64) NOT NULL
);


--
-- Name: catalog_edges; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE IF NOT EXISTS public.catalog_edges (
    edge_id bigint NOT NULL,
    source_class_path text NOT NULL,
    rel_type text NOT NULL,
    target_class_path text NOT NULL,
    metadata jsonb NOT NULL
);

ALTER TABLE ONLY public.catalog_edges FORCE ROW LEVEL SECURITY;


--
-- Name: catalog_edges_edge_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE IF NOT EXISTS public.catalog_edges_edge_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: catalog_edges_edge_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.catalog_edges_edge_id_seq OWNED BY public.catalog_edges.edge_id;


--
-- Name: catalog_nodes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE IF NOT EXISTS public.catalog_nodes (
    class_path text NOT NULL,
    parent_class_path text,
    node_id text NOT NULL,
    kind text NOT NULL,
    domain text NOT NULL,
    tier text NOT NULL,
    title text NOT NULL,
    description text NOT NULL,
    owner_principal_id text NOT NULL,
    version_num integer NOT NULL,
    enabled boolean NOT NULL,
    is_locked boolean NOT NULL,
    allowed_surfaces text[] NOT NULL,
    input_schema jsonb NOT NULL,
    output_schema jsonb NOT NULL,
    data jsonb NOT NULL,
    created_at double precision NOT NULL,
    updated_at double precision NOT NULL,
    pack_seal jsonb,
    CONSTRAINT catalog_nodes_kind_check CHECK ((kind = ANY (ARRAY['instance'::text, 'domain'::text, 'class'::text, 'substrate'::text, 'workflow'::text, 'portal'::text, 'ui_module'::text, 'persona'::text, 'user'::text, 'role'::text, 'cognitive_engine'::text, 'cognitive_profile'::text, 'workpool'::text, 'skill'::text, 'surface'::text, 'room'::text, 'entity'::text, 'context_anchor'::text, 'worker'::text, 'artifact'::text, 'endpoint'::text, 'setting'::text, 'mode'::text, 'report'::text]))),
    CONSTRAINT catalog_nodes_tier_check CHECK ((tier = ANY (ARRAY['primitive'::text, 'composite'::text, 'system'::text, 'user'::text])))
);
ALTER TABLE public.catalog_nodes ADD COLUMN IF NOT EXISTS pack_seal jsonb;

ALTER TABLE ONLY public.catalog_nodes FORCE ROW LEVEL SECURITY;


--
-- Name: catalog_revisions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE IF NOT EXISTS public.catalog_revisions (
    revision_id bigint NOT NULL,
    class_path text NOT NULL,
    kind text NOT NULL,
    version_num integer NOT NULL,
    title text NOT NULL,
    snapshot_json jsonb NOT NULL,
    created_at double precision NOT NULL
);


--
-- Name: catalog_revisions_revision_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE IF NOT EXISTS public.catalog_revisions_revision_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: catalog_revisions_revision_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.catalog_revisions_revision_id_seq OWNED BY public.catalog_revisions.revision_id;


--
-- Name: chat_sync_messages; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE IF NOT EXISTS public.chat_sync_messages (
    id integer NOT NULL,
    room_id character varying(255) NOT NULL,
    message text NOT NULL,
    "timestamp" timestamp without time zone DEFAULT CURRENT_TIMESTAMP NOT NULL
);


--
-- Name: chat_sync_messages_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE IF NOT EXISTS public.chat_sync_messages_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: chat_sync_messages_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.chat_sync_messages_id_seq OWNED BY public.chat_sync_messages.id;


--
-- Name: data_edges; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE IF NOT EXISTS public.data_edges (
    edge_id text DEFAULT ('dedge_'::text || replace((public.uuid_generate_v4())::text, '-'::text, ''::text)) NOT NULL,
    source_record_id text NOT NULL,
    relation_type text NOT NULL,
    target_record_id text NOT NULL,
    domain text NOT NULL,
    owner_principal_id text NOT NULL,
    weight double precision DEFAULT 1.0 NOT NULL,
    metadata jsonb DEFAULT '{}'::jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    CONSTRAINT chk_data_edges_metadata_object CHECK ((jsonb_typeof(metadata) = 'object'::text))
);


--
-- Name: data_records; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE IF NOT EXISTS public.data_records (
    record_id text DEFAULT ('rec_'::text || replace((public.uuid_generate_v4())::text, '-'::text, ''::text)) NOT NULL,
    class_path text NOT NULL,
    domain text NOT NULL,
    owner_principal_id text NOT NULL,
    external_key text,
    data jsonb DEFAULT '{}'::jsonb NOT NULL,
    tags text[] DEFAULT ARRAY[]::text[] NOT NULL,
    observed_at timestamp with time zone,
    embedding public.vector(384),
    created_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    updated_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    CONSTRAINT chk_data_records_data_object CHECK ((jsonb_typeof(data) = 'object'::text))
);


--
-- Name: messages; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE IF NOT EXISTS public.messages (
    message_id text DEFAULT ('msg_'::text || substr(md5(((random())::text || (clock_timestamp())::text)), 1, 16)) NOT NULL,
    room_id text NOT NULL,
    role text NOT NULL,
    content text NOT NULL,
    author_principal_id text,
    metadata jsonb DEFAULT '{}'::jsonb NOT NULL,
    created_at double precision DEFAULT EXTRACT(epoch FROM clock_timestamp()) NOT NULL,
    embedding public.vector(384),
    pinned_at double precision,
    pinned_by text
);
ALTER TABLE public.messages ADD COLUMN IF NOT EXISTS pinned_at double precision;
ALTER TABLE public.messages ADD COLUMN IF NOT EXISTS pinned_by text;


--
-- Name: mode_migration_state; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE IF NOT EXISTS public.mode_migration_state (
    migration_key text NOT NULL,
    applied_at double precision DEFAULT EXTRACT(epoch FROM clock_timestamp()) NOT NULL,
    details jsonb DEFAULT '{}'::jsonb NOT NULL
);


--
-- Name: mode_overrides; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE IF NOT EXISTS public.mode_overrides (
    override_id text DEFAULT ('mov_'::text || replace((public.uuid_generate_v4())::text, '-'::text, ''::text)) NOT NULL,
    mode_class_path text NOT NULL,
    target_class_path text NOT NULL,
    target_kind text NOT NULL,
    field_name text NOT NULL,
    override_value jsonb NOT NULL,
    updated_by text DEFAULT 'system'::text NOT NULL,
    updated_at double precision DEFAULT EXTRACT(epoch FROM clock_timestamp()) NOT NULL,
    CONSTRAINT mode_overrides_field_name_check CHECK ((field_name = ANY (ARRAY['value'::text, 'cron_expression'::text, 'enabled'::text, 'strategy'::text, 'members'::text, 'cognitive_profile_id'::text, 'desired_state'::text]))),
    CONSTRAINT mode_overrides_target_kind_check CHECK ((target_kind = ANY (ARRAY['setting'::text, 'workflow'::text, 'workpool'::text, 'persona'::text, 'cognitive_engine'::text])))
);


--
-- Name: pack_installs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE IF NOT EXISTS public.pack_installs (
    pack_id text NOT NULL,
    publisher_id text NOT NULL,
    key_id text NOT NULL,
    pack_version text NOT NULL,
    pack_seq bigint NOT NULL,
    manifest_digest text NOT NULL,
    manifest_sig text NOT NULL,
    manifest_json jsonb NOT NULL,
    node_list jsonb NOT NULL,
    extension_hooks jsonb DEFAULT '[]'::jsonb NOT NULL,
    installed_at double precision DEFAULT EXTRACT(epoch FROM clock_timestamp()) NOT NULL,
    CONSTRAINT pack_installs_pack_seq_check CHECK ((pack_seq > 0))
);


--
-- Name: pack_licenses; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE IF NOT EXISTS public.pack_licenses (
    pack_id text NOT NULL,
    publisher_id text NOT NULL,
    key_id text NOT NULL,
    license_id text NOT NULL,
    instance_id text NOT NULL,
    customer text NOT NULL,
    tier text NOT NULL,
    lease_token text NOT NULL,
    license_key_enc text,
    issued_at timestamp with time zone NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    lease_valid_until timestamp with time zone NOT NULL,
    grace_days integer NOT NULL,
    seats integer,
    features jsonb DEFAULT '[]'::jsonb NOT NULL,
    activation_mode text NOT NULL,
    last_refresh_at timestamp with time zone,
    last_refresh_error text DEFAULT ''::text NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_by text DEFAULT 'system'::text NOT NULL,
    CONSTRAINT pack_licenses_activation_mode_check CHECK ((activation_mode = ANY (ARRAY['online'::text, 'offline'::text]))),
    CONSTRAINT pack_licenses_grace_days_check CHECK (((grace_days >= 0) AND (grace_days <= 90))),
    CONSTRAINT pack_licenses_seats_check CHECK (((seats IS NULL) OR (seats > 0)))
);


--
-- Name: pack_ui_assets; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE IF NOT EXISTS public.pack_ui_assets (
    pack_id text NOT NULL,
    filename text NOT NULL,
    domain text NOT NULL,
    content text NOT NULL,
    content_type text NOT NULL,
    sha512 text NOT NULL,
    sha256 text NOT NULL,
    byte_size integer NOT NULL,
    is_sealed boolean DEFAULT false NOT NULL,
    pack_version text DEFAULT ''::text NOT NULL,
    updated_at double precision DEFAULT EXTRACT(epoch FROM clock_timestamp()) NOT NULL,
    CONSTRAINT pack_ui_assets_byte_size_check CHECK (((byte_size >= 0) AND (byte_size <= 524288))),
    CONSTRAINT pack_ui_assets_filename_check CHECK ((filename ~ '^[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.(js|css|svg)$'::text))
);

ALTER TABLE ONLY public.pack_ui_assets FORCE ROW LEVEL SECURITY;


--
-- Name: pubkey_authorizations; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE IF NOT EXISTS public.pubkey_authorizations (
    pubkey_hex character(64) NOT NULL,
    npub character varying(64),
    principal_id character varying(64) NOT NULL,
    status character varying(32) DEFAULT 'approved'::character varying NOT NULL,
    authorized_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: room_favorites; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE IF NOT EXISTS public.room_favorites (
    principal_id text NOT NULL,
    room_id text NOT NULL,
    created_at double precision DEFAULT EXTRACT(epoch FROM clock_timestamp()) NOT NULL
);


--
-- Name: room_membership_bootstrap; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE IF NOT EXISTS public.room_membership_bootstrap (
    principal_id text NOT NULL,
    bootstrapped_at double precision DEFAULT EXTRACT(epoch FROM clock_timestamp()) NOT NULL
);


--
-- Name: room_memberships; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE IF NOT EXISTS public.room_memberships (
    principal_id text NOT NULL,
    room_id text NOT NULL,
    joined_at double precision DEFAULT EXTRACT(epoch FROM clock_timestamp()) NOT NULL
);


--
-- Name: scheduled_tasks; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE IF NOT EXISTS public.scheduled_tasks (
    task_id text NOT NULL,
    artifact_id text NOT NULL,
    room_id text NOT NULL,
    owner_principal_id text NOT NULL,
    title text NOT NULL,
    schedule_kind text NOT NULL,
    run_at timestamp with time zone,
    cron_expression text,
    timezone text NOT NULL,
    workflow_class_path text NOT NULL,
    context_json jsonb DEFAULT '{}'::jsonb NOT NULL,
    status text NOT NULL,
    next_run_at timestamp with time zone,
    last_run_at timestamp with time zone,
    last_run_id text,
    last_status text,
    last_error text,
    run_count integer DEFAULT 0 NOT NULL,
    max_runs integer,
    created_by text NOT NULL,
    updated_by text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT scheduled_tasks_context_object_check CHECK ((jsonb_typeof(context_json) = 'object'::text)),
    CONSTRAINT scheduled_tasks_max_runs_check CHECK (((max_runs IS NULL) OR (max_runs >= 1))),
    CONSTRAINT scheduled_tasks_schedule_fields_check CHECK ((((schedule_kind <> 'once'::text) OR (run_at IS NOT NULL)) AND ((schedule_kind <> 'cron'::text) OR ((cron_expression IS NOT NULL) AND public.fn_is_valid_cron_expr(cron_expression))))),
    CONSTRAINT scheduled_tasks_schedule_kind_check CHECK ((schedule_kind = ANY (ARRAY['once'::text, 'cron'::text]))),
    CONSTRAINT scheduled_tasks_status_check CHECK ((status = ANY (ARRAY['active'::text, 'paused'::text, 'completed'::text, 'failed'::text])))
);


--
-- Name: sdlc_job_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE IF NOT EXISTS public.sdlc_job_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: token_usage_ledger; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE IF NOT EXISTS public.token_usage_ledger (
    usage_id text NOT NULL,
    principal_id text NOT NULL,
    role_id text NOT NULL,
    bucket_start timestamp with time zone NOT NULL,
    is_cloud boolean NOT NULL,
    backend text NOT NULL,
    engine_id text NOT NULL,
    profile_id text NOT NULL,
    workpool_id text,
    workflow_class_path text,
    room_id text,
    prompt_tokens integer NOT NULL,
    completion_tokens integer NOT NULL,
    total_tokens integer NOT NULL,
    created_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    CONSTRAINT token_usage_ledger_completion_tokens_check CHECK ((completion_tokens >= 0)),
    CONSTRAINT token_usage_ledger_prompt_tokens_check CHECK ((prompt_tokens >= 0)),
    CONSTRAINT token_usage_ledger_total_tokens_check CHECK ((total_tokens >= 0))
);


--
-- Name: tracker_feat_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE IF NOT EXISTS public.tracker_feat_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: tracker_inc_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE IF NOT EXISTS public.tracker_inc_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: v_cognitive_profiles_resolved; Type: VIEW; Schema: public; Owner: -
--

CREATE OR REPLACE VIEW public.v_cognitive_profiles_resolved AS
 SELECT cp.node_id AS profile_id,
    cp.node_id,
    cp.class_path,
    cp.title AS name,
    cp.title,
    cp.description,
    cp.is_locked,
    (cp.enabled AND COALESCE(eng.enabled, false)) AS enabled,
    cp.enabled AS profile_enabled,
    COALESCE(eng.enabled, false) AS engine_enabled,
    COALESCE(NULLIF(btrim((eng.data ->> 'engine_id'::text)), ''::text), NULLIF(regexp_replace(eng.node_id, '^engine_'::text, ''::text), ''::text), NULLIF(btrim((cp.data ->> 'engine_id'::text)), ''::text), ''::text) AS engine_id,
    COALESCE(eng.class_path, ''::text) AS engine_class_path,
    COALESCE(eng.title, ''::text) AS engine_name,
    COALESCE(NULLIF(btrim((eng.data ->> 'backend'::text)), ''::text), NULLIF(btrim((cp.data ->> 'backend'::text)), ''::text), ''::text) AS backend,
    COALESCE(NULLIF(btrim((eng.data ->> 'model_name'::text)), ''::text), NULLIF(btrim((cp.data ->> 'model_name'::text)), ''::text), ''::text) AS model_name,
    COALESCE(NULLIF(btrim((eng.data ->> 'device_id'::text)), ''::text), NULLIF(btrim((cp.data ->> 'device_id'::text)), ''::text), ''::text) AS device_id,
        CASE
            WHEN ((COALESCE(btrim((eng.data ->> 'port'::text)), btrim((cp.data ->> 'port'::text)), ''::text) <> ''::text) AND pg_input_is_valid(COALESCE(btrim((eng.data ->> 'port'::text)), btrim((cp.data ->> 'port'::text))), 'integer'::text)) THEN (COALESCE(btrim((eng.data ->> 'port'::text)), btrim((cp.data ->> 'port'::text))))::integer
            ELSE NULL::integer
        END AS port,
        CASE
            WHEN ((COALESCE(btrim((eng.data ->> 'max_model_len'::text)), btrim((cp.data ->> 'max_model_len'::text)), ''::text) <> ''::text) AND pg_input_is_valid(COALESCE(btrim((eng.data ->> 'max_model_len'::text)), btrim((cp.data ->> 'max_model_len'::text))), 'integer'::text)) THEN (COALESCE(btrim((eng.data ->> 'max_model_len'::text)), btrim((cp.data ->> 'max_model_len'::text))))::integer
            ELSE NULL::integer
        END AS max_model_len,
    COALESCE((eng.data ->> 'image'::text), (cp.data ->> 'image'::text), ''::text) AS image,
    COALESCE((eng.data ->> 'kv_cache_dtype'::text), (cp.data ->> 'kv_cache_dtype'::text), ''::text) AS kv_cache_dtype,
        CASE
            WHEN ((COALESCE(btrim((eng.data ->> 'gpu_memory_utilization'::text)), btrim((cp.data ->> 'gpu_memory_utilization'::text)), ''::text) <> ''::text) AND pg_input_is_valid(COALESCE(btrim((eng.data ->> 'gpu_memory_utilization'::text)), btrim((cp.data ->> 'gpu_memory_utilization'::text))), 'double precision'::text)) THEN (COALESCE(btrim((eng.data ->> 'gpu_memory_utilization'::text)), btrim((cp.data ->> 'gpu_memory_utilization'::text))))::double precision
            ELSE (0.0)::double precision
        END AS gpu_memory_utilization,
    COALESCE((eng.data ->> 'quantization'::text), (cp.data ->> 'quantization'::text), ''::text) AS quantization,
    COALESCE(((eng.data ->> 'enable_prefix_caching'::text))::boolean, ((cp.data ->> 'enable_prefix_caching'::text))::boolean, false) AS enable_prefix_caching,
    COALESCE(((eng.data ->> 'enforce_eager'::text))::boolean, ((cp.data ->> 'enforce_eager'::text))::boolean, false) AS enforce_eager,
    COALESCE(((eng.data ->> 'is_boot_preset'::text))::boolean, ((eng.data ->> 'boot_preset'::text))::boolean, ((cp.data ->> 'is_boot_preset'::text))::boolean, ((cp.data ->> 'boot_preset'::text))::boolean, false) AS is_boot_preset,
    COALESCE((eng.data -> 'engine_args'::text), (cp.data -> 'engine_args'::text), '{}'::jsonb) AS engine_args,
    COALESCE((eng.data -> 'extra_args'::text), (cp.data -> 'extra_args'::text), '[]'::jsonb) AS extra_args,
    COALESCE((eng.data ->> 'api_base_url'::text), (cp.data ->> 'api_base_url'::text), ''::text) AS api_base_url,
    COALESCE((eng.data ->> 'endpoint_class_path'::text), (cp.data ->> 'endpoint_class_path'::text), ''::text) AS endpoint_class_path,
    COALESCE((eng.data -> 'allowed_hosts'::text), (cp.data -> 'allowed_hosts'::text), '[]'::jsonb) AS allowed_hosts,
    COALESCE((eng.data ->> 'secret_env_key'::text), (cp.data ->> 'secret_env_key'::text), ''::text) AS secret_env_key,
    COALESCE((eng.data -> 'extra_headers'::text), (cp.data -> 'extra_headers'::text), '{}'::jsonb) AS extra_headers,
    COALESCE(NULLIF(btrim((cp.data ->> 'task'::text)), ''::text), 'text_to_text'::text) AS task,
        CASE
            WHEN ((COALESCE(btrim((cp.data ->> 'temperature'::text)), ''::text) <> ''::text) AND pg_input_is_valid(btrim((cp.data ->> 'temperature'::text)), 'double precision'::text)) THEN (btrim((cp.data ->> 'temperature'::text)))::double precision
            ELSE NULL::double precision
        END AS temperature,
        CASE
            WHEN ((COALESCE(btrim((cp.data ->> 'top_p'::text)), ''::text) <> ''::text) AND pg_input_is_valid(btrim((cp.data ->> 'top_p'::text)), 'double precision'::text)) THEN (btrim((cp.data ->> 'top_p'::text)))::double precision
            ELSE NULL::double precision
        END AS top_p,
        CASE
            WHEN ((COALESCE(NULLIF(btrim((cp.data ->> 'max_tokens'::text)), ''::text), NULLIF(btrim(((cp.data -> 'sampling_params'::text) ->> 'max_tokens'::text)), ''::text), ''::text) <> ''::text) AND pg_input_is_valid(COALESCE(NULLIF(btrim((cp.data ->> 'max_tokens'::text)), ''::text), NULLIF(btrim(((cp.data -> 'sampling_params'::text) ->> 'max_tokens'::text)), ''::text)), 'integer'::text)) THEN (COALESCE(NULLIF(btrim((cp.data ->> 'max_tokens'::text)), ''::text), NULLIF(btrim(((cp.data -> 'sampling_params'::text) ->> 'max_tokens'::text)), ''::text)))::integer
            ELSE NULL::integer
        END AS max_tokens,
        CASE
            WHEN ((COALESCE(btrim((cp.data ->> 'timeout_sec'::text)), ''::text) <> ''::text) AND pg_input_is_valid(btrim((cp.data ->> 'timeout_sec'::text)), 'integer'::text)) THEN (btrim((cp.data ->> 'timeout_sec'::text)))::integer
            ELSE NULL::integer
        END AS timeout_sec,
    COALESCE(((cp.data ->> 'is_default'::text))::boolean, false) AS is_default,
    COALESCE(NULLIF(btrim(((cp.data -> 'sampling_params'::text) ->> 'reasoning_effort'::text)), ''::text), NULLIF(btrim((cp.data ->> 'reasoning_effort'::text)), ''::text), ''::text) AS reasoning_effort,
    COALESCE((cp.data -> 'sampling_params'::text), '{}'::jsonb) AS sampling_params,
    COALESCE((eng.data -> 'roles'::text), (cp.data -> 'roles'::text), '[]'::jsonb) AS roles,
    (COALESCE(eng.data, '{}'::jsonb) || COALESCE(cp.data, '{}'::jsonb)) AS effective_data,
    (COALESCE(eng.data, '{}'::jsonb) || COALESCE(cp.data, '{}'::jsonb)) AS data
   FROM (public.catalog_nodes cp
     LEFT JOIN public.catalog_nodes eng ON (((eng.kind = 'cognitive_engine'::text) AND (eng.class_path <> 'system.default.cognitive_engine'::text) AND (((eng.data ->> 'engine_id'::text) = (cp.data ->> 'engine_id'::text)) OR (eng.node_id = (cp.data ->> 'engine_id'::text)) OR (eng.class_path = (cp.data ->> 'engine_id'::text)) OR (eng.class_path = ('cognition.engine.'::text || COALESCE((cp.data ->> 'engine_id'::text), ''::text)))))))
  WHERE ((cp.kind = 'cognitive_profile'::text) AND (cp.class_path <> 'system.default.cognitive_profile'::text));


--
-- Name: workflow_approvals; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE IF NOT EXISTS public.workflow_approvals (
    approval_id text NOT NULL,
    run_id text NOT NULL,
    step_id text NOT NULL,
    action text NOT NULL,
    requester_principal text NOT NULL,
    target_role text DEFAULT 'admin'::text NOT NULL,
    param_hash text NOT NULL,
    invocation_params jsonb NOT NULL,
    status text DEFAULT 'pending'::text NOT NULL,
    resolution_notes text,
    resolved_by_principal text,
    created_at double precision DEFAULT EXTRACT(epoch FROM clock_timestamp()) NOT NULL,
    resolved_at double precision,
    executed_at double precision
);


--
-- Name: workflow_runs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE IF NOT EXISTS public.workflow_runs (
    run_id text NOT NULL,
    workflow_id text NOT NULL,
    tag text NOT NULL,
    source_surface text NOT NULL,
    source_room_id text,
    triggered_by_principal text NOT NULL,
    current_step_id text,
    current_step_index integer DEFAULT 0 NOT NULL,
    status text DEFAULT 'running'::text NOT NULL,
    context_json jsonb DEFAULT '{}'::jsonb NOT NULL,
    error_message text,
    created_at double precision DEFAULT EXTRACT(epoch FROM clock_timestamp()) NOT NULL,
    updated_at double precision DEFAULT EXTRACT(epoch FROM clock_timestamp()) NOT NULL,
    completed_at double precision,
    suspended_step_id text,
    approval_id text
);


--
-- Name: catalog_edges edge_id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.catalog_edges ALTER COLUMN edge_id SET DEFAULT nextval('public.catalog_edges_edge_id_seq'::regclass);


--
-- Name: catalog_revisions revision_id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.catalog_revisions ALTER COLUMN revision_id SET DEFAULT nextval('public.catalog_revisions_revision_id_seq'::regclass);


--
-- Name: chat_sync_messages id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chat_sync_messages ALTER COLUMN id SET DEFAULT nextval('public.chat_sync_messages_id_seq'::regclass);


--
-- Name: artifacts artifacts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

DO $flock_ddl$ BEGIN
    ALTER TABLE ONLY public.artifacts
    ADD CONSTRAINT artifacts_pkey PRIMARY KEY (artifact_id);
EXCEPTION WHEN duplicate_object OR duplicate_table OR invalid_table_definition THEN NULL;
END $flock_ddl$;


--
-- Name: audit_ledger audit_ledger_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

DO $flock_ddl$ BEGIN
    ALTER TABLE ONLY public.audit_ledger
    ADD CONSTRAINT audit_ledger_pkey PRIMARY KEY (entry_id);
EXCEPTION WHEN duplicate_object OR duplicate_table OR invalid_table_definition THEN NULL;
END $flock_ddl$;


--
-- Name: catalog_edges catalog_edges_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

DO $flock_ddl$ BEGIN
    ALTER TABLE ONLY public.catalog_edges
    ADD CONSTRAINT catalog_edges_pkey PRIMARY KEY (edge_id);
EXCEPTION WHEN duplicate_object OR duplicate_table OR invalid_table_definition THEN NULL;
END $flock_ddl$;


--
-- Name: catalog_edges catalog_edges_source_class_path_rel_type_target_class_path_key; Type: CONSTRAINT; Schema: public; Owner: -
--

DO $flock_ddl$ BEGIN
    ALTER TABLE ONLY public.catalog_edges
    ADD CONSTRAINT catalog_edges_source_class_path_rel_type_target_class_path_key UNIQUE (source_class_path, rel_type, target_class_path);
EXCEPTION WHEN duplicate_object OR duplicate_table OR invalid_table_definition THEN NULL;
END $flock_ddl$;


--
-- Name: catalog_nodes catalog_nodes_node_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

DO $flock_ddl$ BEGIN
    ALTER TABLE ONLY public.catalog_nodes
    ADD CONSTRAINT catalog_nodes_node_id_key UNIQUE (node_id);
EXCEPTION WHEN duplicate_object OR duplicate_table OR invalid_table_definition THEN NULL;
END $flock_ddl$;


--
-- Name: catalog_nodes catalog_nodes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

DO $flock_ddl$ BEGIN
    ALTER TABLE ONLY public.catalog_nodes
    ADD CONSTRAINT catalog_nodes_pkey PRIMARY KEY (class_path);
EXCEPTION WHEN duplicate_object OR duplicate_table OR invalid_table_definition THEN NULL;
END $flock_ddl$;


--
-- Name: catalog_revisions catalog_revisions_class_path_version_num_key; Type: CONSTRAINT; Schema: public; Owner: -
--

DO $flock_ddl$ BEGIN
    ALTER TABLE ONLY public.catalog_revisions
    ADD CONSTRAINT catalog_revisions_class_path_version_num_key UNIQUE (class_path, version_num);
EXCEPTION WHEN duplicate_object OR duplicate_table OR invalid_table_definition THEN NULL;
END $flock_ddl$;


--
-- Name: catalog_revisions catalog_revisions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

DO $flock_ddl$ BEGIN
    ALTER TABLE ONLY public.catalog_revisions
    ADD CONSTRAINT catalog_revisions_pkey PRIMARY KEY (revision_id);
EXCEPTION WHEN duplicate_object OR duplicate_table OR invalid_table_definition THEN NULL;
END $flock_ddl$;


--
-- Name: chat_sync_messages chat_sync_messages_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

DO $flock_ddl$ BEGIN
    ALTER TABLE ONLY public.chat_sync_messages
    ADD CONSTRAINT chat_sync_messages_pkey PRIMARY KEY (id);
EXCEPTION WHEN duplicate_object OR duplicate_table OR invalid_table_definition THEN NULL;
END $flock_ddl$;


--
-- Name: data_edges data_edges_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

DO $flock_ddl$ BEGIN
    ALTER TABLE ONLY public.data_edges
    ADD CONSTRAINT data_edges_pkey PRIMARY KEY (edge_id);
EXCEPTION WHEN duplicate_object OR duplicate_table OR invalid_table_definition THEN NULL;
END $flock_ddl$;


--
-- Name: data_records data_records_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

DO $flock_ddl$ BEGIN
    ALTER TABLE ONLY public.data_records
    ADD CONSTRAINT data_records_pkey PRIMARY KEY (record_id);
EXCEPTION WHEN duplicate_object OR duplicate_table OR invalid_table_definition THEN NULL;
END $flock_ddl$;


--
-- Name: messages messages_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

DO $flock_ddl$ BEGIN
    ALTER TABLE ONLY public.messages
    ADD CONSTRAINT messages_pkey PRIMARY KEY (message_id);
EXCEPTION WHEN duplicate_object OR duplicate_table OR invalid_table_definition THEN NULL;
END $flock_ddl$;


--
-- Name: mode_migration_state mode_migration_state_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

DO $flock_ddl$ BEGIN
    ALTER TABLE ONLY public.mode_migration_state
    ADD CONSTRAINT mode_migration_state_pkey PRIMARY KEY (migration_key);
EXCEPTION WHEN duplicate_object OR duplicate_table OR invalid_table_definition THEN NULL;
END $flock_ddl$;


--
-- Name: mode_overrides mode_overrides_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

DO $flock_ddl$ BEGIN
    ALTER TABLE ONLY public.mode_overrides
    ADD CONSTRAINT mode_overrides_pkey PRIMARY KEY (override_id);
EXCEPTION WHEN duplicate_object OR duplicate_table OR invalid_table_definition THEN NULL;
END $flock_ddl$;


--
-- Name: pack_installs pack_installs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

DO $flock_ddl$ BEGIN
    ALTER TABLE ONLY public.pack_installs
    ADD CONSTRAINT pack_installs_pkey PRIMARY KEY (pack_id);
EXCEPTION WHEN duplicate_object OR duplicate_table OR invalid_table_definition THEN NULL;
END $flock_ddl$;


--
-- Name: pack_licenses pack_licenses_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

DO $flock_ddl$ BEGIN
    ALTER TABLE ONLY public.pack_licenses
    ADD CONSTRAINT pack_licenses_pkey PRIMARY KEY (pack_id);
EXCEPTION WHEN duplicate_object OR duplicate_table OR invalid_table_definition THEN NULL;
END $flock_ddl$;


--
-- Name: pack_ui_assets pack_ui_assets_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

DO $flock_ddl$ BEGIN
    ALTER TABLE ONLY public.pack_ui_assets
    ADD CONSTRAINT pack_ui_assets_pkey PRIMARY KEY (pack_id, filename);
EXCEPTION WHEN duplicate_object OR duplicate_table OR invalid_table_definition THEN NULL;
END $flock_ddl$;


--
-- Name: pubkey_authorizations pubkey_authorizations_npub_key; Type: CONSTRAINT; Schema: public; Owner: -
--

DO $flock_ddl$ BEGIN
    ALTER TABLE ONLY public.pubkey_authorizations
    ADD CONSTRAINT pubkey_authorizations_npub_key UNIQUE (npub);
EXCEPTION WHEN duplicate_object OR duplicate_table OR invalid_table_definition THEN NULL;
END $flock_ddl$;


--
-- Name: pubkey_authorizations pubkey_authorizations_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

DO $flock_ddl$ BEGIN
    ALTER TABLE ONLY public.pubkey_authorizations
    ADD CONSTRAINT pubkey_authorizations_pkey PRIMARY KEY (pubkey_hex);
EXCEPTION WHEN duplicate_object OR duplicate_table OR invalid_table_definition THEN NULL;
END $flock_ddl$;


--
-- Name: room_favorites room_favorites_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

DO $flock_ddl$ BEGIN
    ALTER TABLE ONLY public.room_favorites
    ADD CONSTRAINT room_favorites_pkey PRIMARY KEY (principal_id, room_id);
EXCEPTION WHEN duplicate_object OR duplicate_table OR invalid_table_definition THEN NULL;
END $flock_ddl$;


--
-- Name: room_membership_bootstrap room_membership_bootstrap_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

DO $flock_ddl$ BEGIN
    ALTER TABLE ONLY public.room_membership_bootstrap
    ADD CONSTRAINT room_membership_bootstrap_pkey PRIMARY KEY (principal_id);
EXCEPTION WHEN duplicate_object OR duplicate_table OR invalid_table_definition THEN NULL;
END $flock_ddl$;


--
-- Name: room_memberships room_memberships_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

DO $flock_ddl$ BEGIN
    ALTER TABLE ONLY public.room_memberships
    ADD CONSTRAINT room_memberships_pkey PRIMARY KEY (principal_id, room_id);
EXCEPTION WHEN duplicate_object OR duplicate_table OR invalid_table_definition THEN NULL;
END $flock_ddl$;


--
-- Name: scheduled_tasks scheduled_tasks_artifact_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

DO $flock_ddl$ BEGIN
    ALTER TABLE ONLY public.scheduled_tasks
    ADD CONSTRAINT scheduled_tasks_artifact_id_key UNIQUE (artifact_id);
EXCEPTION WHEN duplicate_object OR duplicate_table OR invalid_table_definition THEN NULL;
END $flock_ddl$;


--
-- Name: scheduled_tasks scheduled_tasks_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

DO $flock_ddl$ BEGIN
    ALTER TABLE ONLY public.scheduled_tasks
    ADD CONSTRAINT scheduled_tasks_pkey PRIMARY KEY (task_id);
EXCEPTION WHEN duplicate_object OR duplicate_table OR invalid_table_definition THEN NULL;
END $flock_ddl$;


--
-- Name: token_usage_ledger token_usage_ledger_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

DO $flock_ddl$ BEGIN
    ALTER TABLE ONLY public.token_usage_ledger
    ADD CONSTRAINT token_usage_ledger_pkey PRIMARY KEY (usage_id);
EXCEPTION WHEN duplicate_object OR duplicate_table OR invalid_table_definition THEN NULL;
END $flock_ddl$;


--
-- Name: data_edges uq_data_edges_triple; Type: CONSTRAINT; Schema: public; Owner: -
--

DO $flock_ddl$ BEGIN
    ALTER TABLE ONLY public.data_edges
    ADD CONSTRAINT uq_data_edges_triple UNIQUE (source_record_id, relation_type, target_record_id);
EXCEPTION WHEN duplicate_object OR duplicate_table OR invalid_table_definition THEN NULL;
END $flock_ddl$;


--
-- Name: mode_overrides uq_mode_overrides_mode_target_field; Type: CONSTRAINT; Schema: public; Owner: -
--

DO $flock_ddl$ BEGIN
    ALTER TABLE ONLY public.mode_overrides
    ADD CONSTRAINT uq_mode_overrides_mode_target_field UNIQUE (mode_class_path, target_class_path, field_name);
EXCEPTION WHEN duplicate_object OR duplicate_table OR invalid_table_definition THEN NULL;
END $flock_ddl$;


--
-- Name: workflow_approvals workflow_approvals_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

DO $flock_ddl$ BEGIN
    ALTER TABLE ONLY public.workflow_approvals
    ADD CONSTRAINT workflow_approvals_pkey PRIMARY KEY (approval_id);
EXCEPTION WHEN duplicate_object OR duplicate_table OR invalid_table_definition THEN NULL;
END $flock_ddl$;


--
-- Name: workflow_runs workflow_runs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

DO $flock_ddl$ BEGIN
    ALTER TABLE ONLY public.workflow_runs
    ADD CONSTRAINT workflow_runs_pkey PRIMARY KEY (run_id);
EXCEPTION WHEN duplicate_object OR duplicate_table OR invalid_table_definition THEN NULL;
END $flock_ddl$;


--
-- Name: idx_artifacts_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX IF NOT EXISTS idx_artifacts_owner ON public.artifacts USING btree (owner_type, owner_id);


--
-- Name: idx_audit_ledger_ts; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX IF NOT EXISTS idx_audit_ledger_ts ON public.audit_ledger USING btree ("timestamp");


--
-- Name: idx_catalog_edges_source; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX IF NOT EXISTS idx_catalog_edges_source ON public.catalog_edges USING btree (source_class_path, rel_type);


--
-- Name: idx_catalog_edges_target; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX IF NOT EXISTS idx_catalog_edges_target ON public.catalog_edges USING btree (target_class_path, rel_type);


--
-- Name: idx_catalog_nodes_data_gin; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX IF NOT EXISTS idx_catalog_nodes_data_gin ON public.catalog_nodes USING gin (data);


--
-- Name: idx_catalog_nodes_kind_domain; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX IF NOT EXISTS idx_catalog_nodes_kind_domain ON public.catalog_nodes USING btree (kind, domain);


--
-- Name: idx_catalog_nodes_node_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX IF NOT EXISTS idx_catalog_nodes_node_id ON public.catalog_nodes USING btree (node_id);


--
-- Name: idx_catalog_nodes_oidc_iss_sub; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX IF NOT EXISTS idx_catalog_nodes_oidc_iss_sub ON public.catalog_nodes USING btree ((((data -> 'oidc'::text) ->> 'iss'::text)), (((data -> 'oidc'::text) ->> 'sub'::text))) WHERE ((kind = 'user'::text) AND (((data -> 'oidc'::text) ->> 'iss'::text) IS NOT NULL) AND (((data -> 'oidc'::text) ->> 'sub'::text) IS NOT NULL));


--
-- Name: idx_catalog_nodes_pack_seal_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX IF NOT EXISTS idx_catalog_nodes_pack_seal_id ON public.catalog_nodes USING btree (((pack_seal ->> 'pack_id'::text))) WHERE (pack_seal IS NOT NULL);


--
-- Name: idx_catalog_nodes_parent; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX IF NOT EXISTS idx_catalog_nodes_parent ON public.catalog_nodes USING btree (parent_class_path);


--
-- Name: idx_catalog_revisions_cp; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX IF NOT EXISTS idx_catalog_revisions_cp ON public.catalog_revisions USING btree (class_path, version_num DESC);


--
-- Name: idx_data_edges_domain_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX IF NOT EXISTS idx_data_edges_domain_owner ON public.data_edges USING btree (domain, owner_principal_id);


--
-- Name: idx_data_edges_source_rel; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX IF NOT EXISTS idx_data_edges_source_rel ON public.data_edges USING btree (source_record_id, relation_type);


--
-- Name: idx_data_edges_target_rel; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX IF NOT EXISTS idx_data_edges_target_rel ON public.data_edges USING btree (target_record_id, relation_type);


--
-- Name: idx_data_records_class_ext_key; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX IF NOT EXISTS idx_data_records_class_ext_key ON public.data_records USING btree (class_path, external_key) WHERE (external_key IS NOT NULL);


--
-- Name: idx_data_records_class_observed; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX IF NOT EXISTS idx_data_records_class_observed ON public.data_records USING btree (class_path, observed_at DESC NULLS LAST, created_at DESC);


--
-- Name: idx_data_records_data_gin; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX IF NOT EXISTS idx_data_records_data_gin ON public.data_records USING gin (data);


--
-- Name: idx_data_records_domain_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX IF NOT EXISTS idx_data_records_domain_owner ON public.data_records USING btree (domain, owner_principal_id);


--
-- Name: idx_data_records_embedding_hnsw; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX IF NOT EXISTS idx_data_records_embedding_hnsw ON public.data_records USING hnsw (embedding public.vector_cosine_ops);


--
-- Name: idx_data_records_tags_gin; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX IF NOT EXISTS idx_data_records_tags_gin ON public.data_records USING gin (tags);


--
-- Name: idx_messages_embedding_cosine; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX IF NOT EXISTS idx_messages_embedding_cosine ON public.messages USING hnsw (embedding public.vector_cosine_ops);


--
-- Name: idx_messages_room_pinned; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX IF NOT EXISTS idx_messages_room_pinned ON public.messages USING btree (room_id, pinned_at DESC) WHERE (pinned_at IS NOT NULL);


--
-- Name: idx_messages_room_ts; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX IF NOT EXISTS idx_messages_room_ts ON public.messages USING btree (room_id, created_at);


--
-- Name: idx_mode_overrides_mode; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX IF NOT EXISTS idx_mode_overrides_mode ON public.mode_overrides USING btree (mode_class_path);


--
-- Name: idx_mode_overrides_target; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX IF NOT EXISTS idx_mode_overrides_target ON public.mode_overrides USING btree (target_class_path, target_kind);


--
-- Name: idx_pack_installs_node_list_gin; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX IF NOT EXISTS idx_pack_installs_node_list_gin ON public.pack_installs USING gin (node_list);


--
-- Name: idx_pack_ui_assets_domain; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX IF NOT EXISTS idx_pack_ui_assets_domain ON public.pack_ui_assets USING btree (domain);


--
-- Name: idx_room_favorites_principal_ts; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX IF NOT EXISTS idx_room_favorites_principal_ts ON public.room_favorites USING btree (principal_id, created_at DESC);


--
-- Name: idx_room_memberships_principal; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX IF NOT EXISTS idx_room_memberships_principal ON public.room_memberships USING btree (principal_id, joined_at DESC);


--
-- Name: idx_room_memberships_room; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX IF NOT EXISTS idx_room_memberships_room ON public.room_memberships USING btree (room_id, principal_id);


--
-- Name: idx_scheduled_tasks_due; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX IF NOT EXISTS idx_scheduled_tasks_due ON public.scheduled_tasks USING btree (status, next_run_at) WHERE ((status = 'active'::text) AND (next_run_at IS NOT NULL));


--
-- Name: idx_scheduled_tasks_owner; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX IF NOT EXISTS idx_scheduled_tasks_owner ON public.scheduled_tasks USING btree (owner_principal_id, status);


--
-- Name: idx_scheduled_tasks_room; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX IF NOT EXISTS idx_scheduled_tasks_room ON public.scheduled_tasks USING btree (room_id, created_at DESC);


--
-- Name: idx_token_usage_ledger_created_cloud; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX IF NOT EXISTS idx_token_usage_ledger_created_cloud ON public.token_usage_ledger USING btree (created_at DESC, is_cloud);


--
-- Name: idx_token_usage_ledger_principal_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX IF NOT EXISTS idx_token_usage_ledger_principal_created ON public.token_usage_ledger USING btree (principal_id, created_at DESC);


--
-- Name: idx_workflow_approvals_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX IF NOT EXISTS idx_workflow_approvals_status ON public.workflow_approvals USING btree (status);


--
-- Name: idx_workflow_runs_created_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX IF NOT EXISTS idx_workflow_runs_created_at ON public.workflow_runs USING btree (created_at DESC);


--
-- Name: idx_workflow_runs_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX IF NOT EXISTS idx_workflow_runs_status ON public.workflow_runs USING btree (status);


--
-- Name: idx_workflow_runs_status_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX IF NOT EXISTS idx_workflow_runs_status_created ON public.workflow_runs USING btree (status, created_at DESC);


--
-- Name: catalog_nodes trg_catalog_nodes_after; Type: TRIGGER; Schema: public; Owner: -
--

DROP TRIGGER IF EXISTS trg_catalog_nodes_after ON public.catalog_nodes;
CREATE TRIGGER trg_catalog_nodes_after AFTER INSERT OR UPDATE ON public.catalog_nodes FOR EACH ROW EXECUTE FUNCTION public.sync_catalog_edges_fn();


--
-- Name: catalog_nodes trg_catalog_nodes_before; Type: TRIGGER; Schema: public; Owner: -
--

DROP TRIGGER IF EXISTS trg_catalog_nodes_before ON public.catalog_nodes;
CREATE TRIGGER trg_catalog_nodes_before BEFORE INSERT OR DELETE OR UPDATE ON public.catalog_nodes FOR EACH ROW EXECUTE FUNCTION public.fn_catalog_nodes_before();


--
-- Name: catalog_nodes trg_catalog_nodes_setting_contract; Type: TRIGGER; Schema: public; Owner: -
--

DROP TRIGGER IF EXISTS trg_catalog_nodes_setting_contract ON public.catalog_nodes;
CREATE TRIGGER trg_catalog_nodes_setting_contract BEFORE INSERT OR UPDATE ON public.catalog_nodes FOR EACH ROW WHEN ((new.kind = 'setting'::text)) EXECUTE FUNCTION public.fn_catalog_setting_contract();


--
-- Name: catalog_edges catalog_edges_source_class_path_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

DO $flock_ddl$ BEGIN
    ALTER TABLE ONLY public.catalog_edges
    ADD CONSTRAINT catalog_edges_source_class_path_fkey FOREIGN KEY (source_class_path) REFERENCES public.catalog_nodes(class_path) ON UPDATE CASCADE ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED;
EXCEPTION WHEN duplicate_object OR duplicate_table OR invalid_table_definition THEN NULL;
END $flock_ddl$;


--
-- Name: catalog_nodes catalog_nodes_parent_class_path_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

DO $flock_ddl$ BEGIN
    ALTER TABLE ONLY public.catalog_nodes
    ADD CONSTRAINT catalog_nodes_parent_class_path_fkey FOREIGN KEY (parent_class_path) REFERENCES public.catalog_nodes(class_path) ON UPDATE CASCADE ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED;
EXCEPTION WHEN duplicate_object OR duplicate_table OR invalid_table_definition THEN NULL;
END $flock_ddl$;


--
-- Name: data_edges data_edges_source_record_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

DO $flock_ddl$ BEGIN
    ALTER TABLE ONLY public.data_edges
    ADD CONSTRAINT data_edges_source_record_id_fkey FOREIGN KEY (source_record_id) REFERENCES public.data_records(record_id) ON DELETE CASCADE;
EXCEPTION WHEN duplicate_object OR duplicate_table OR invalid_table_definition THEN NULL;
END $flock_ddl$;


--
-- Name: data_edges data_edges_target_record_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

DO $flock_ddl$ BEGIN
    ALTER TABLE ONLY public.data_edges
    ADD CONSTRAINT data_edges_target_record_id_fkey FOREIGN KEY (target_record_id) REFERENCES public.data_records(record_id) ON DELETE CASCADE;
EXCEPTION WHEN duplicate_object OR duplicate_table OR invalid_table_definition THEN NULL;
END $flock_ddl$;


--
-- Name: data_records data_records_class_path_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

DO $flock_ddl$ BEGIN
    ALTER TABLE ONLY public.data_records
    ADD CONSTRAINT data_records_class_path_fkey FOREIGN KEY (class_path) REFERENCES public.catalog_nodes(class_path) ON UPDATE CASCADE ON DELETE RESTRICT;
EXCEPTION WHEN duplicate_object OR duplicate_table OR invalid_table_definition THEN NULL;
END $flock_ddl$;


--
-- Name: mode_overrides mode_overrides_mode_class_path_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

DO $flock_ddl$ BEGIN
    ALTER TABLE ONLY public.mode_overrides
    ADD CONSTRAINT mode_overrides_mode_class_path_fkey FOREIGN KEY (mode_class_path) REFERENCES public.catalog_nodes(class_path) ON UPDATE CASCADE ON DELETE CASCADE;
EXCEPTION WHEN duplicate_object OR duplicate_table OR invalid_table_definition THEN NULL;
END $flock_ddl$;


--
-- Name: mode_overrides mode_overrides_target_class_path_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

DO $flock_ddl$ BEGIN
    ALTER TABLE ONLY public.mode_overrides
    ADD CONSTRAINT mode_overrides_target_class_path_fkey FOREIGN KEY (target_class_path) REFERENCES public.catalog_nodes(class_path) ON UPDATE CASCADE ON DELETE CASCADE;
EXCEPTION WHEN duplicate_object OR duplicate_table OR invalid_table_definition THEN NULL;
END $flock_ddl$;


--
-- Name: scheduled_tasks scheduled_tasks_artifact_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

DO $flock_ddl$ BEGIN
    ALTER TABLE ONLY public.scheduled_tasks
    ADD CONSTRAINT scheduled_tasks_artifact_id_fkey FOREIGN KEY (artifact_id) REFERENCES public.artifacts(artifact_id) ON DELETE CASCADE;
EXCEPTION WHEN duplicate_object OR duplicate_table OR invalid_table_definition THEN NULL;
END $flock_ddl$;


--
-- Name: catalog_edges; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.catalog_edges ENABLE ROW LEVEL SECURITY;

--
-- Name: catalog_nodes; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.catalog_nodes ENABLE ROW LEVEL SECURITY;

--
-- Name: catalog_nodes flock_app_delete; Type: POLICY; Schema: public; Owner: -
--

DROP POLICY IF EXISTS flock_app_delete ON public.catalog_nodes;
CREATE POLICY flock_app_delete ON public.catalog_nodes FOR DELETE TO flock_app USING (((pack_seal IS NULL) AND (NOT public.fn_is_sealed_node(class_path))));


--
-- Name: catalog_edges flock_app_edges_delete; Type: POLICY; Schema: public; Owner: -
--

DROP POLICY IF EXISTS flock_app_edges_delete ON public.catalog_edges;
CREATE POLICY flock_app_edges_delete ON public.catalog_edges FOR DELETE TO flock_app USING ((NOT public.fn_is_sealed_node(source_class_path)));


--
-- Name: catalog_edges flock_app_edges_insert; Type: POLICY; Schema: public; Owner: -
--

DROP POLICY IF EXISTS flock_app_edges_insert ON public.catalog_edges;
CREATE POLICY flock_app_edges_insert ON public.catalog_edges FOR INSERT TO flock_app WITH CHECK ((NOT public.fn_is_sealed_node(source_class_path)));


--
-- Name: catalog_edges flock_app_edges_select; Type: POLICY; Schema: public; Owner: -
--

DROP POLICY IF EXISTS flock_app_edges_select ON public.catalog_edges;
CREATE POLICY flock_app_edges_select ON public.catalog_edges FOR SELECT TO flock_app USING (true);


--
-- Name: catalog_edges flock_app_edges_update; Type: POLICY; Schema: public; Owner: -
--

DROP POLICY IF EXISTS flock_app_edges_update ON public.catalog_edges;
CREATE POLICY flock_app_edges_update ON public.catalog_edges FOR UPDATE TO flock_app USING ((NOT public.fn_is_sealed_node(source_class_path))) WITH CHECK ((NOT public.fn_is_sealed_node(source_class_path)));


--
-- Name: catalog_nodes flock_app_insert; Type: POLICY; Schema: public; Owner: -
--

DROP POLICY IF EXISTS flock_app_insert ON public.catalog_nodes;
CREATE POLICY flock_app_insert ON public.catalog_nodes FOR INSERT TO flock_app WITH CHECK (((pack_seal IS NULL) AND (NOT public.fn_is_sealed_node(class_path))));


--
-- Name: pack_ui_assets flock_app_pack_ui_assets_delete; Type: POLICY; Schema: public; Owner: -
--

DROP POLICY IF EXISTS flock_app_pack_ui_assets_delete ON public.pack_ui_assets;
CREATE POLICY flock_app_pack_ui_assets_delete ON public.pack_ui_assets FOR DELETE TO flock_app USING (((NOT is_sealed) AND (NOT (EXISTS ( SELECT 1
   FROM public.pack_installs pi
  WHERE (pi.pack_id = pack_ui_assets.pack_id)))) AND (domain <> ALL (ARRAY['cognition'::text, 'database'::text, 'docs'::text, 'ekv'::text, 'http'::text, 'hypervisor'::text, 'identity'::text, 'inference'::text, 'room'::text, 'sdlc'::text, 'system'::text, 'tracker'::text, 'web'::text, 'workflow'::text]))));


--
-- Name: pack_ui_assets flock_app_pack_ui_assets_insert; Type: POLICY; Schema: public; Owner: -
--

DROP POLICY IF EXISTS flock_app_pack_ui_assets_insert ON public.pack_ui_assets;
CREATE POLICY flock_app_pack_ui_assets_insert ON public.pack_ui_assets FOR INSERT TO flock_app WITH CHECK (((NOT is_sealed) AND (NOT (EXISTS ( SELECT 1
   FROM public.pack_installs pi
  WHERE (pi.pack_id = pack_ui_assets.pack_id)))) AND (domain <> ALL (ARRAY['cognition'::text, 'database'::text, 'docs'::text, 'ekv'::text, 'http'::text, 'hypervisor'::text, 'identity'::text, 'inference'::text, 'room'::text, 'sdlc'::text, 'system'::text, 'tracker'::text, 'web'::text, 'workflow'::text]))));


--
-- Name: pack_ui_assets flock_app_pack_ui_assets_select; Type: POLICY; Schema: public; Owner: -
--

DROP POLICY IF EXISTS flock_app_pack_ui_assets_select ON public.pack_ui_assets;
CREATE POLICY flock_app_pack_ui_assets_select ON public.pack_ui_assets FOR SELECT TO flock_app USING (true);


--
-- Name: pack_ui_assets flock_app_pack_ui_assets_update; Type: POLICY; Schema: public; Owner: -
--

DROP POLICY IF EXISTS flock_app_pack_ui_assets_update ON public.pack_ui_assets;
CREATE POLICY flock_app_pack_ui_assets_update ON public.pack_ui_assets FOR UPDATE TO flock_app USING (((NOT is_sealed) AND (NOT (EXISTS ( SELECT 1
   FROM public.pack_installs pi
  WHERE (pi.pack_id = pack_ui_assets.pack_id)))) AND (domain <> ALL (ARRAY['cognition'::text, 'database'::text, 'docs'::text, 'ekv'::text, 'http'::text, 'hypervisor'::text, 'identity'::text, 'inference'::text, 'room'::text, 'sdlc'::text, 'system'::text, 'tracker'::text, 'web'::text, 'workflow'::text])))) WITH CHECK (((NOT is_sealed) AND (NOT (EXISTS ( SELECT 1
   FROM public.pack_installs pi
  WHERE (pi.pack_id = pack_ui_assets.pack_id)))) AND (domain <> ALL (ARRAY['cognition'::text, 'database'::text, 'docs'::text, 'ekv'::text, 'http'::text, 'hypervisor'::text, 'identity'::text, 'inference'::text, 'room'::text, 'sdlc'::text, 'system'::text, 'tracker'::text, 'web'::text, 'workflow'::text]))));


--
-- Name: catalog_nodes flock_app_select; Type: POLICY; Schema: public; Owner: -
--

DROP POLICY IF EXISTS flock_app_select ON public.catalog_nodes;
CREATE POLICY flock_app_select ON public.catalog_nodes FOR SELECT TO flock_app USING (true);


--
-- Name: catalog_nodes flock_app_update; Type: POLICY; Schema: public; Owner: -
--

DROP POLICY IF EXISTS flock_app_update ON public.catalog_nodes;
CREATE POLICY flock_app_update ON public.catalog_nodes FOR UPDATE TO flock_app USING (((pack_seal IS NULL) AND (NOT public.fn_is_sealed_node(class_path)))) WITH CHECK (((pack_seal IS NULL) AND (NOT public.fn_is_sealed_node(class_path))));


--
-- Name: catalog_nodes flock_pack_installer_all; Type: POLICY; Schema: public; Owner: -
--

DROP POLICY IF EXISTS flock_pack_installer_all ON public.catalog_nodes;
CREATE POLICY flock_pack_installer_all ON public.catalog_nodes TO flock_pack_installer USING (true) WITH CHECK (true);


--
-- Name: catalog_edges flock_pack_installer_edges_all; Type: POLICY; Schema: public; Owner: -
--

DROP POLICY IF EXISTS flock_pack_installer_edges_all ON public.catalog_edges;
CREATE POLICY flock_pack_installer_edges_all ON public.catalog_edges TO flock_pack_installer USING (true) WITH CHECK (true);


--
-- Name: pack_ui_assets flock_pack_installer_pack_ui_assets_all; Type: POLICY; Schema: public; Owner: -
--

DROP POLICY IF EXISTS flock_pack_installer_pack_ui_assets_all ON public.pack_ui_assets;
CREATE POLICY flock_pack_installer_pack_ui_assets_all ON public.pack_ui_assets TO flock_pack_installer USING (true) WITH CHECK (true);


--
-- Name: pack_ui_assets; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.pack_ui_assets ENABLE ROW LEVEL SECURITY;

--
-- PostgreSQL database dump complete
--



DO $flock_ddl$ BEGIN
    ALTER TABLE public.catalog_nodes DROP CONSTRAINT IF EXISTS catalog_nodes_kind_check;
    ALTER TABLE public.catalog_nodes ADD CONSTRAINT catalog_nodes_kind_check CHECK ((kind = ANY (ARRAY['instance'::text, 'domain'::text, 'class'::text, 'substrate'::text, 'workflow'::text, 'portal'::text, 'ui_module'::text, 'persona'::text, 'user'::text, 'role'::text, 'cognitive_engine'::text, 'cognitive_profile'::text, 'workpool'::text, 'skill'::text, 'surface'::text, 'room'::text, 'entity'::text, 'context_anchor'::text, 'worker'::text, 'artifact'::text, 'endpoint'::text, 'setting'::text, 'mode'::text, 'report'::text])));
EXCEPTION WHEN duplicate_object THEN NULL;
END $flock_ddl$;
