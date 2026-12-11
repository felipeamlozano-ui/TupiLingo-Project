-- =============================================================================
-- 08_sec_p0_restrict_economy_rls.sql
-- P0 Segurança: Revoga INSERT/UPDATE/DELETE direto de `authenticated` em
-- `users_userprofile` e tabelas de economia/recompensas/progresso, mantendo
-- apenas SELECT do próprio usuário via RLS e mutações via RPCs SECURITY DEFINER
-- (ou backend com service_role).
-- =============================================================================

-- ── 1. users_userprofile: somente SELECT do próprio usuário ───────────────────
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM information_schema.tables WHERE table_schema = 'public' AND table_name = 'users_userprofile') THEN
        DROP POLICY IF EXISTS p_user_profile_sec_p0 ON users_userprofile;
        DROP POLICY IF EXISTS p_user_profile_select_own ON users_userprofile;

        CREATE POLICY p_user_profile_select_own ON users_userprofile
            FOR SELECT TO authenticated
            USING (
                auth.uid()::text = supabase_uid::text
            );

        REVOKE ALL ON public.users_userprofile FROM anon;
        REVOKE INSERT, UPDATE, DELETE ON public.users_userprofile FROM authenticated;
        GRANT SELECT ON public.users_userprofile TO authenticated;
        GRANT ALL ON public.users_userprofile TO service_role, postgres;
    END IF;
END $$;

-- ── 2. Tabelas de economia, recompensas e progresso: somente SELECT próprio ───
DO $$
BEGIN
    -- users_cosmetics (user_id)
    IF EXISTS (SELECT 1 FROM information_schema.tables WHERE table_schema = 'public' AND table_name = 'users_cosmetics') THEN
        DROP POLICY IF EXISTS p_cosmetics_sec_p0 ON users_cosmetics;
        DROP POLICY IF EXISTS p_cosmetics_select_own ON users_cosmetics;

        CREATE POLICY p_cosmetics_select_own ON users_cosmetics
            FOR SELECT TO authenticated
            USING (
                user_id IN (SELECT id FROM users_userprofile WHERE supabase_uid::text = auth.uid()::text)
            );

        REVOKE ALL ON public.users_cosmetics FROM anon;
        REVOKE INSERT, UPDATE, DELETE ON public.users_cosmetics FROM authenticated;
        GRANT SELECT ON public.users_cosmetics TO authenticated;
        GRANT ALL ON public.users_cosmetics TO service_role, postgres;
    END IF;

    -- users_cosmetic_purchases (user_id)
    IF EXISTS (SELECT 1 FROM information_schema.tables WHERE table_schema = 'public' AND table_name = 'users_cosmetic_purchases') THEN
        DROP POLICY IF EXISTS p_purchases_sec_p0 ON users_cosmetic_purchases;
        DROP POLICY IF EXISTS p_purchases_select_own ON users_cosmetic_purchases;

        CREATE POLICY p_purchases_select_own ON users_cosmetic_purchases
            FOR SELECT TO authenticated
            USING (
                user_id IN (SELECT id FROM users_userprofile WHERE supabase_uid::text = auth.uid()::text)
            );

        REVOKE ALL ON public.users_cosmetic_purchases FROM anon;
        REVOKE INSERT, UPDATE, DELETE ON public.users_cosmetic_purchases FROM authenticated;
        GRANT SELECT ON public.users_cosmetic_purchases TO authenticated;
        GRANT ALL ON public.users_cosmetic_purchases TO service_role, postgres;
    END IF;

    -- trilha_userchestreward (user_id)
    IF EXISTS (SELECT 1 FROM information_schema.tables WHERE table_schema = 'public' AND table_name = 'trilha_userchestreward') THEN
        DROP POLICY IF EXISTS p_user_chest_sec_p0 ON trilha_userchestreward;
        DROP POLICY IF EXISTS p_user_chest_select_own ON trilha_userchestreward;

        CREATE POLICY p_user_chest_select_own ON trilha_userchestreward
            FOR SELECT TO authenticated
            USING (
                user_id IN (SELECT id FROM users_userprofile WHERE supabase_uid::text = auth.uid()::text)
            );

        REVOKE ALL ON public.trilha_userchestreward FROM anon;
        REVOKE INSERT, UPDATE, DELETE ON public.trilha_userchestreward FROM authenticated;
        GRANT SELECT ON public.trilha_userchestreward TO authenticated;
        GRANT ALL ON public.trilha_userchestreward TO service_role, postgres;
    END IF;

    -- users_userachievement (user_id)
    IF EXISTS (SELECT 1 FROM information_schema.tables WHERE table_schema = 'public' AND table_name = 'users_userachievement') THEN
        DROP POLICY IF EXISTS p_user_achievement_sec_p0 ON users_userachievement;
        DROP POLICY IF EXISTS p_user_achievement_select_own ON users_userachievement;

        CREATE POLICY p_user_achievement_select_own ON users_userachievement
            FOR SELECT TO authenticated
            USING (
                user_id IN (SELECT id FROM users_userprofile WHERE supabase_uid::text = auth.uid()::text)
            );

        REVOKE ALL ON public.users_userachievement FROM anon;
        REVOKE INSERT, UPDATE, DELETE ON public.users_userachievement FROM authenticated;
        GRANT SELECT ON public.users_userachievement TO authenticated;
        GRANT ALL ON public.users_userachievement TO service_role, postgres;
    END IF;

    -- users_daily_study_log (user_id)
    IF EXISTS (SELECT 1 FROM information_schema.tables WHERE table_schema = 'public' AND table_name = 'users_daily_study_log') THEN
        DROP POLICY IF EXISTS p_daily_log_sec_p0 ON users_daily_study_log;
        DROP POLICY IF EXISTS p_daily_log_select_own ON users_daily_study_log;

        CREATE POLICY p_daily_log_select_own ON users_daily_study_log
            FOR SELECT TO authenticated
            USING (
                user_id IN (SELECT id FROM users_userprofile WHERE supabase_uid::text = auth.uid()::text)
            );

        REVOKE ALL ON public.users_daily_study_log FROM anon;
        REVOKE INSERT, UPDATE, DELETE ON public.users_daily_study_log FROM authenticated;
        GRANT SELECT ON public.users_daily_study_log TO authenticated;
        GRANT ALL ON public.users_daily_study_log TO service_role, postgres;
    END IF;

    -- users_userlesson (usuario_id)
    IF EXISTS (SELECT 1 FROM information_schema.tables WHERE table_schema = 'public' AND table_name = 'users_userlesson') THEN
        DROP POLICY IF EXISTS p_user_lesson_sec_p0 ON users_userlesson;
        DROP POLICY IF EXISTS p_user_lesson_select_own ON users_userlesson;

        CREATE POLICY p_user_lesson_select_own ON users_userlesson
            FOR SELECT TO authenticated
            USING (
                usuario_id IN (SELECT id FROM users_userprofile WHERE supabase_uid::text = auth.uid()::text)
            );

        REVOKE ALL ON public.users_userlesson FROM anon;
        REVOKE INSERT, UPDATE, DELETE ON public.users_userlesson FROM authenticated;
        GRANT SELECT ON public.users_userlesson TO authenticated;
        GRANT ALL ON public.users_userlesson TO service_role, postgres;
    END IF;

    -- trilha_userlesson (usuario_id, legado/alias)
    IF EXISTS (SELECT 1 FROM information_schema.tables WHERE table_schema = 'public' AND table_name = 'trilha_userlesson') THEN
        DROP POLICY IF EXISTS p_user_lesson_sec_p0 ON trilha_userlesson;
        DROP POLICY IF EXISTS p_user_lesson_select_own ON trilha_userlesson;

        CREATE POLICY p_user_lesson_select_own ON trilha_userlesson
            FOR SELECT TO authenticated
            USING (
                usuario_id IN (SELECT id FROM users_userprofile WHERE supabase_uid::text = auth.uid()::text)
            );

        REVOKE ALL ON public.trilha_userlesson FROM anon;
        REVOKE INSERT, UPDATE, DELETE ON public.trilha_userlesson FROM authenticated;
        GRANT SELECT ON public.trilha_userlesson TO authenticated;
        GRANT ALL ON public.trilha_userlesson TO service_role, postgres;
    END IF;
END $$;
