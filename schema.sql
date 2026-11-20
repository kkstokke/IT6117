--
-- PostgreSQL database dump
--
-- Dumped from database version 16.15
-- Dumped by pg_dump version 16.15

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

CREATE SCHEMA public;

--
-- Name: SCHEMA public; Type: COMMENT; Schema: -; Owner: -
--

COMMENT ON SCHEMA public IS 'standard public schema';

SET default_tablespace = '';

SET default_table_access_method = heap;

--
-- Name: diagnoses; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.diagnoses (
    id bigint NOT NULL,
    journal_id bigint NOT NULL,
    document_id bigint,
    date date,
    at_age double precision,
    code text,
    icd integer,
    text text NOT NULL,
    created_at timestamp(0) without time zone,
    updated_at timestamp(0) without time zone,
    text_tsv tsvector,
    person_id bigint
);

--
-- Name: documents; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.documents (
    id bigint NOT NULL,
    journal_id bigint NOT NULL,
    person_id bigint,
    department_reshid integer,
    department_name text,
    document_date date,
    type text,
    episode_start date,
    episode_end date,
    profession text,
    referral_start date,
    referral_end date,
    care_level text,
    ocr_confidence double precision,
    ocr_pagecount integer,
    created_at timestamp(0) without time zone,
    updated_at timestamp(0) without time zone,
    person_birth_date date,
    person_death_date date,
    person_age double precision,
    person_gender character varying(255),
    person_birth_place text,
    person_birth_county text,
    person_birth_country text,
    person_residence_place text,
    person_residence_postcode integer,
    person_residence_county text,
    person_lmr boolean,
    person_dar boolean,
    person_dar_causes text,
    person_dar_assists text,
    person_dar_diagnoses text,
    journal_archive_creator text,
    journal_institution text,
    journal_avlxmloid text,
    journal_first_contact date,
    journal_last_contact date,
    journal_identifier text,
    CONSTRAINT documents_person_gender_check CHECK (((person_gender)::text = ANY (ARRAY[('male'::character varying)::text, ('female'::character varying)::text, ('unknown'::character varying)::text])))
);

--
-- Name: journals; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.journals (
    id bigint NOT NULL,
    person_id bigint,
    archive_creator text,
    institution text,
    avlxmloid text NOT NULL,
    first_contact date,
    last_contact date,
    type character varying(255) NOT NULL,
    ocr_state character varying(255),
    ocr_error text,
    ocr_confidence double precision,
    ocr_pagecount integer,
    created_at timestamp(0) without time zone,
    updated_at timestamp(0) without time zone,
    identifier text,
    person_birth_date date,
    person_death_date date,
    person_age double precision,
    person_gender character varying(255),
    person_birth_place text,
    person_birth_county text,
    person_birth_country text,
    person_residence_place text,
    person_residence_postcode integer,
    person_residence_county text,
    person_lmr boolean,
    person_dar boolean,
    person_dar_causes text,
    person_dar_assists text,
    person_dar_diagnoses text,
    comment text,
    CONSTRAINT journals_ocr_state_check CHECK (((ocr_state)::text = ANY (ARRAY['indexing'::text, 'indexed'::text, 'legacy'::text, 'migrating'::text, 'partial'::text, 'failed'::text, 'missing'::text, 'skipped'::text]))),
    CONSTRAINT journals_person_gender_check CHECK (((person_gender)::text = ANY (ARRAY[('male'::character varying)::text, ('female'::character varying)::text, ('unknown'::character varying)::text]))),
    CONSTRAINT journals_type_check CHECK (((type)::text = ANY (ARRAY[('dpj'::character varying)::text, ('epj'::character varying)::text])))
);

--
-- Name: ocr_document_term_stats; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ocr_document_term_stats (
    term text NOT NULL,
    document_count bigint DEFAULT 0 NOT NULL,
    hit_count bigint DEFAULT 0 NOT NULL,
    created_at timestamp(0) without time zone,
    updated_at timestamp(0) without time zone,
    CONSTRAINT ocr_document_term_stats_document_count_nonnegative CHECK ((document_count >= 0)),
    CONSTRAINT ocr_document_term_stats_hit_count_nonnegative CHECK ((hit_count >= 0))
);


--
-- Name: ocr_document_terms_pages; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ocr_document_terms_pages (
    ocr_document_id bigint NOT NULL,
    term text NOT NULL,
    pages integer[] NOT NULL,
    created_at timestamp(0) without time zone,
    updated_at timestamp(0) without time zone
);


--
-- Name: ocr_documents; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ocr_documents (
    id bigint NOT NULL,
    person_id bigint,
    journal_id bigint,
    document_id bigint,
    ocr_tool_id bigint,
    text text NOT NULL,
    text_tsv tsvector,
    page_count integer NOT NULL,
    confidence double precision,
    converted_at date,
    created_at timestamp(0) without time zone,
    updated_at timestamp(0) without time zone,
    page_offsets_mbchar integer[] DEFAULT '{}'::integer[] NOT NULL
);


--
-- Name: ocr_tools; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ocr_tools (
    id bigint NOT NULL,
    name text NOT NULL,
    version_norm text NOT NULL,
    version text,
    description text,
    created_at timestamp(0) without time zone,
    updated_at timestamp(0) without time zone
);


--
-- Name: persons; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.persons (
    id bigint NOT NULL,
    birth_date date,
    death_date date,
    age double precision,
    gender character varying(255),
    birth_place text,
    birth_county text,
    birth_country text,
    residence_place text,
    residence_postcode integer,
    residence_county text,
    created_at timestamp(0) without time zone,
    updated_at timestamp(0) without time zone,
    lmr boolean,
    dar boolean,
    dar_causes text,
    dar_assists text,
    dar_diagnoses text,
    journal_count smallint DEFAULT '0'::smallint NOT NULL,
    CONSTRAINT persons_gender_check CHECK (((gender)::text = ANY (ARRAY[('male'::character varying)::text, ('female'::character varying)::text, ('unknown'::character varying)::text])))
);


--
-- Name: procedures; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.procedures (
    id bigint NOT NULL,
    document_id bigint NOT NULL,
    date date,
    at_age double precision,
    code text,
    created_at timestamp(0) without time zone,
    updated_at timestamp(0) without time zone,
    journal_id bigint NOT NULL,
    person_id bigint
);


--
-- Name: diagnoses diagnoses_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.diagnoses
    ADD CONSTRAINT diagnoses_pkey PRIMARY KEY (id);


--
-- Name: documents documents_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.documents
    ADD CONSTRAINT documents_pkey PRIMARY KEY (id);


--
-- Name: journals journals_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.journals
    ADD CONSTRAINT journals_pkey PRIMARY KEY (id);


--
-- Name: ocr_document_term_stats ocr_document_term_stats_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ocr_document_term_stats
    ADD CONSTRAINT ocr_document_term_stats_pkey PRIMARY KEY (term);


--
-- Name: ocr_document_terms_pages ocr_document_terms_pages_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ocr_document_terms_pages
    ADD CONSTRAINT ocr_document_terms_pages_pkey PRIMARY KEY (ocr_document_id, term);


--
-- Name: ocr_documents ocr_documents_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ocr_documents
    ADD CONSTRAINT ocr_documents_pkey PRIMARY KEY (id);


--
-- Name: ocr_tools ocr_tools_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ocr_tools
    ADD CONSTRAINT ocr_tools_pkey PRIMARY KEY (id);


--
-- Name: persons persons_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.persons
    ADD CONSTRAINT persons_pkey PRIMARY KEY (id);


--
-- Name: procedures procedures_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.procedures
    ADD CONSTRAINT procedures_pkey PRIMARY KEY (id);


--
-- Name: diagnoses_at_age_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX diagnoses_at_age_idx ON public.diagnoses USING btree (at_age);


--
-- Name: diagnoses_code_trgm_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX diagnoses_code_trgm_idx ON public.diagnoses USING gin (code public.gin_trgm_ops);


--
-- Name: diagnoses_date_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX diagnoses_date_idx ON public.diagnoses USING btree (date);


--
-- Name: diagnoses_document_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX diagnoses_document_id_idx ON public.diagnoses USING btree (document_id);


--
-- Name: diagnoses_journal_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX diagnoses_journal_id_idx ON public.diagnoses USING btree (journal_id);


--
-- Name: diagnoses_person_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX diagnoses_person_id_idx ON public.diagnoses USING btree (person_id);


--
-- Name: documents_care_level_index; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX documents_care_level_index ON public.documents USING btree (care_level);


--
-- Name: documents_department_name_index; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX documents_department_name_index ON public.documents USING gin (department_name public.gin_trgm_ops);


--
-- Name: documents_department_reshid_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX documents_department_reshid_idx ON public.documents USING btree (department_reshid);


--
-- Name: documents_document_date_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX documents_document_date_idx ON public.documents USING btree (document_date);


--
-- Name: documents_episode_end_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX documents_episode_end_idx ON public.documents USING btree (episode_end);


--
-- Name: documents_episode_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX documents_episode_start_idx ON public.documents USING btree (episode_start);


--
-- Name: documents_journal_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX documents_journal_id_idx ON public.documents USING btree (journal_id);


--
-- Name: documents_ocr_confidence_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX documents_ocr_confidence_idx ON public.documents USING btree (ocr_confidence);


--
-- Name: documents_ocr_pagecount_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX documents_ocr_pagecount_idx ON public.documents USING btree (ocr_pagecount);


--
-- Name: documents_person_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX documents_person_id_idx ON public.documents USING btree (person_id);


--
-- Name: documents_profession_index; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX documents_profession_index ON public.documents USING btree (profession);


--
-- Name: documents_referral_end_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX documents_referral_end_idx ON public.documents USING btree (referral_end);


--
-- Name: documents_referral_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX documents_referral_start_idx ON public.documents USING btree (referral_start);


--
-- Name: documents_type_index; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX documents_type_index ON public.documents USING btree (type);


--
-- Name: idx_diagnoses_tsv_gin; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_diagnoses_tsv_gin ON public.diagnoses USING gin (text_tsv) WITH (fastupdate=off);


--
-- Name: idx_documents_age; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_documents_age ON public.documents USING btree (person_age);


--
-- Name: idx_documents_archive_creator_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_documents_archive_creator_trgm ON public.documents USING gin (journal_archive_creator public.gin_trgm_ops);


--
-- Name: idx_documents_avlxmloid_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_documents_avlxmloid_trgm ON public.documents USING gin (journal_avlxmloid public.gin_trgm_ops);


--
-- Name: idx_documents_birth_country_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_documents_birth_country_trgm ON public.documents USING gin (person_birth_country public.gin_trgm_ops);


--
-- Name: idx_documents_birth_county_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_documents_birth_county_trgm ON public.documents USING gin (person_birth_county public.gin_trgm_ops);


--
-- Name: idx_documents_birth_date; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_documents_birth_date ON public.documents USING btree (person_birth_date);


--
-- Name: idx_documents_birth_place_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_documents_birth_place_trgm ON public.documents USING gin (person_birth_place public.gin_trgm_ops);


--
-- Name: idx_documents_dar_assists_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_documents_dar_assists_trgm ON public.documents USING gin (person_dar_assists public.gin_trgm_ops);


--
-- Name: idx_documents_dar_causes_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_documents_dar_causes_trgm ON public.documents USING gin (person_dar_causes public.gin_trgm_ops);


--
-- Name: idx_documents_dar_diagnoses_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_documents_dar_diagnoses_trgm ON public.documents USING gin (person_dar_diagnoses public.gin_trgm_ops);


--
-- Name: idx_documents_death_date; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_documents_death_date ON public.documents USING btree (person_death_date);


--
-- Name: idx_documents_first_contact; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_documents_first_contact ON public.documents USING btree (journal_first_contact);


--
-- Name: idx_documents_institution_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_documents_institution_trgm ON public.documents USING gin (journal_institution public.gin_trgm_ops);


--
-- Name: idx_documents_last_contact; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_documents_last_contact ON public.documents USING btree (journal_last_contact);


--
-- Name: idx_documents_residence_county_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_documents_residence_county_trgm ON public.documents USING gin (person_residence_county public.gin_trgm_ops);


--
-- Name: idx_documents_residence_place_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_documents_residence_place_trgm ON public.documents USING gin (person_residence_place public.gin_trgm_ops);


--
-- Name: idx_documents_residence_postcode; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_documents_residence_postcode ON public.documents USING btree (person_residence_postcode);


--
-- Name: idx_journals_age; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_journals_age ON public.journals USING btree (person_age);


--
-- Name: idx_journals_archive_creator_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_journals_archive_creator_trgm ON public.journals USING gin (archive_creator public.gin_trgm_ops);


--
-- Name: idx_journals_avlxmloid_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_journals_avlxmloid_trgm ON public.journals USING gin (avlxmloid public.gin_trgm_ops);


--
-- Name: idx_journals_birth_country_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_journals_birth_country_trgm ON public.journals USING gin (person_birth_country public.gin_trgm_ops);


--
-- Name: idx_journals_birth_county_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_journals_birth_county_trgm ON public.journals USING gin (person_birth_county public.gin_trgm_ops);


--
-- Name: idx_journals_birth_date; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_journals_birth_date ON public.journals USING btree (person_birth_date);


--
-- Name: idx_journals_birth_place_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_journals_birth_place_trgm ON public.journals USING gin (person_birth_place public.gin_trgm_ops);


--
-- Name: idx_journals_comment_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_journals_comment_trgm ON public.journals USING gin (comment public.gin_trgm_ops);


--
-- Name: idx_journals_dar_assists_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_journals_dar_assists_trgm ON public.journals USING gin (person_dar_assists public.gin_trgm_ops);


--
-- Name: idx_journals_dar_causes_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_journals_dar_causes_trgm ON public.journals USING gin (person_dar_causes public.gin_trgm_ops);


--
-- Name: idx_journals_dar_diagnoses_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_journals_dar_diagnoses_trgm ON public.journals USING gin (person_dar_diagnoses public.gin_trgm_ops);


--
-- Name: idx_journals_death_date; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_journals_death_date ON public.journals USING btree (person_death_date);


--
-- Name: idx_journals_first_contact; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_journals_first_contact ON public.journals USING btree (first_contact);


--
-- Name: idx_journals_institution_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_journals_institution_trgm ON public.journals USING gin (institution public.gin_trgm_ops);


--
-- Name: idx_journals_last_contact; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_journals_last_contact ON public.journals USING btree (last_contact);


--
-- Name: idx_journals_ocr_confidence; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_journals_ocr_confidence ON public.journals USING btree (ocr_confidence);


--
-- Name: idx_journals_ocr_pagecount; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_journals_ocr_pagecount ON public.journals USING btree (ocr_pagecount);


--
-- Name: idx_journals_residence_county_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_journals_residence_county_trgm ON public.journals USING gin (person_residence_county public.gin_trgm_ops);


--
-- Name: idx_journals_residence_place_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_journals_residence_place_trgm ON public.journals USING gin (person_residence_place public.gin_trgm_ops);


--
-- Name: idx_journals_residence_postcode; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_journals_residence_postcode ON public.journals USING btree (person_residence_postcode);


--
-- Name: idx_ocr_documents_text_tsv_gin; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_ocr_documents_text_tsv_gin ON public.ocr_documents USING gin (text_tsv) WITH (fastupdate=off);


--
-- Name: idx_persons_dar_assists_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_persons_dar_assists_trgm ON public.persons USING gin (dar_assists public.gin_trgm_ops);


--
-- Name: idx_persons_dar_causes_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_persons_dar_causes_trgm ON public.persons USING gin (dar_causes public.gin_trgm_ops);


--
-- Name: idx_persons_dar_diagnoses_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_persons_dar_diagnoses_trgm ON public.persons USING gin (dar_diagnoses public.gin_trgm_ops);


--
-- Name: journals_person_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX journals_person_id_idx ON public.journals USING btree (person_id);


--
-- Name: ocr_document_term_stats_term_pattern_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ocr_document_term_stats_term_pattern_idx ON public.ocr_document_term_stats USING btree (term text_pattern_ops);


--
-- Name: ocr_document_terms_pages_term_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ocr_document_terms_pages_term_idx ON public.ocr_document_terms_pages USING btree (term);


--
-- Name: ocr_document_terms_pages_term_pattern_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ocr_document_terms_pages_term_pattern_idx ON public.ocr_document_terms_pages USING btree (term text_pattern_ops);


--
-- Name: ocr_documents_document_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ocr_documents_document_id_idx ON public.ocr_documents USING btree (document_id);


--
-- Name: ocr_documents_identity_unique; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX ocr_documents_identity_unique ON public.ocr_documents USING btree (COALESCE(person_id, (0)::bigint), COALESCE(journal_id, (0)::bigint), COALESCE(document_id, (0)::bigint));


--
-- Name: ocr_documents_journal_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ocr_documents_journal_id_idx ON public.ocr_documents USING btree (journal_id);


--
-- Name: ocr_documents_ocr_tool_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ocr_documents_ocr_tool_id_idx ON public.ocr_documents USING btree (ocr_tool_id);


--
-- Name: ocr_documents_person_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ocr_documents_person_id_idx ON public.ocr_documents USING btree (person_id);


--
-- Name: persons_age_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX persons_age_idx ON public.persons USING btree (age);


--
-- Name: persons_birth_country_trgm_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX persons_birth_country_trgm_idx ON public.persons USING gin (birth_country public.gin_trgm_ops);


--
-- Name: persons_birth_county_trgm_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX persons_birth_county_trgm_idx ON public.persons USING gin (birth_county public.gin_trgm_ops);


--
-- Name: persons_birth_date_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX persons_birth_date_idx ON public.persons USING btree (birth_date);


--
-- Name: persons_birth_place_trgm_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX persons_birth_place_trgm_idx ON public.persons USING gin (birth_place public.gin_trgm_ops);


--
-- Name: persons_death_date_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX persons_death_date_idx ON public.persons USING btree (death_date);


--
-- Name: persons_residence_county_trgm_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX persons_residence_county_trgm_idx ON public.persons USING gin (residence_county public.gin_trgm_ops);


--
-- Name: persons_residence_place_trgm_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX persons_residence_place_trgm_idx ON public.persons USING gin (residence_place public.gin_trgm_ops);


--
-- Name: persons_residence_postcode_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX persons_residence_postcode_idx ON public.persons USING btree (residence_postcode);


--
-- Name: procedures_at_age_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX procedures_at_age_idx ON public.procedures USING btree (at_age);


--
-- Name: procedures_code_trgm_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX procedures_code_trgm_idx ON public.procedures USING gin (code public.gin_trgm_ops);


--
-- Name: procedures_date_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX procedures_date_idx ON public.procedures USING btree (date);


--
-- Name: procedures_document_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX procedures_document_id_idx ON public.procedures USING btree (document_id);


--
-- Name: procedures_journal_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX procedures_journal_id_idx ON public.procedures USING btree (journal_id);


--
-- Name: procedures_person_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX procedures_person_id_idx ON public.procedures USING btree (person_id);


--
-- Name: diagnoses diagnoses_document_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.diagnoses
    ADD CONSTRAINT diagnoses_document_id FOREIGN KEY (document_id) REFERENCES public.documents(id) ON DELETE CASCADE;
--
-- Name: diagnoses diagnoses_journal_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.diagnoses
    ADD CONSTRAINT diagnoses_journal_id FOREIGN KEY (journal_id) REFERENCES public.journals(id) ON DELETE CASCADE;
--
-- Name: diagnoses diagnoses_person_id_foreign; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.diagnoses
    ADD CONSTRAINT diagnoses_person_id_foreign FOREIGN KEY (person_id) REFERENCES public.persons(id);
--
-- Name: documents documents_journal_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.documents
    ADD CONSTRAINT documents_journal_id FOREIGN KEY (journal_id) REFERENCES public.journals(id) ON DELETE CASCADE;
--
-- Name: documents documents_person_id_foreign; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.documents
    ADD CONSTRAINT documents_person_id_foreign FOREIGN KEY (person_id) REFERENCES public.persons(id);
--
-- Name: journals journals_person_id_foreign; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.journals
    ADD CONSTRAINT journals_person_id_foreign FOREIGN KEY (person_id) REFERENCES public.persons(id) ON DELETE CASCADE;
--
-- Name: ocr_document_terms_pages ocr_document_terms_pages_document_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ocr_document_terms_pages
    ADD CONSTRAINT ocr_document_terms_pages_document_id FOREIGN KEY (ocr_document_id) REFERENCES public.ocr_documents(id) ON DELETE CASCADE;
--
-- Name: ocr_documents ocr_documents_document_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ocr_documents
    ADD CONSTRAINT ocr_documents_document_id FOREIGN KEY (document_id) REFERENCES public.documents(id);
--
-- Name: ocr_documents ocr_documents_journal_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ocr_documents
    ADD CONSTRAINT ocr_documents_journal_id FOREIGN KEY (journal_id) REFERENCES public.journals(id);
--
-- Name: ocr_documents ocr_documents_ocr_tool_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ocr_documents
    ADD CONSTRAINT ocr_documents_ocr_tool_id FOREIGN KEY (ocr_tool_id) REFERENCES public.ocr_tools(id);
--
-- Name: ocr_documents ocr_documents_person_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ocr_documents
    ADD CONSTRAINT ocr_documents_person_id FOREIGN KEY (person_id) REFERENCES public.persons(id);
--
-- Name: procedures procedures_document_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.procedures
    ADD CONSTRAINT procedures_document_id FOREIGN KEY (document_id) REFERENCES public.documents(id) ON DELETE CASCADE;
--
-- Name: procedures procedures_journal_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.procedures
    ADD CONSTRAINT procedures_journal_id FOREIGN KEY (journal_id) REFERENCES public.journals(id);
--
-- Name: procedures procedures_person_id_foreign; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.procedures
    ADD CONSTRAINT procedures_person_id_foreign FOREIGN KEY (person_id) REFERENCES public.persons(id);
--
-- PostgreSQL database dump complete
--