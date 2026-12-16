import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from hypothesis import given, strategies as st
from openai import APIStatusError

from thesys import api, db, extraction, llm, worker
from thesys.citations import citation_key, citation_preview, resolve
from thesys.evidence import Quote, literal_evidence
from thesys.segmentation import MAX_EXCERPT_SPANS, excerpt_spans
from thesys.structure import parse_xml


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(db, 'DATA', tmp_path)
    token = 'diagnostico-local-teste-autenticado'
    monkeypatch.setenv('THESYS_USERS', db.dump({'teste': token}))
    monkeypatch.delenv('QDRANT_URL', raising=False)
    for key, value in {'LLM_MODEL': 'gpt-5-nano', 'LLM_BASE_URL': 'https://example.test/v1', 'LLM_API_KEY': 'fixture',
                       'LLM_BUDGET_USD': '1', 'LLM_PRICE_INPUT': '0', 'LLM_PRICE_OUTPUT': '0'}.items():
        monkeypatch.setenv(key, value)
    with TestClient(api.app, headers={'Authorization': 'Bearer ' + token}) as client:
        key = client.post('/projects', json={'name': 'Diagnóstico'}).raise_for_status().json()['id']
        yield client, key, '/projects/' + key


def completion(content, *, finish='stop', refusal=None):
    usage = SimpleNamespace(prompt_tokens=55, completion_tokens=23, completion_tokens_details=SimpleNamespace(reasoning_tokens=7))
    return SimpleNamespace(usage=usage, choices=[SimpleNamespace(finish_reason=finish, message=SimpleNamespace(content=content, refusal=refusal))])


def stub(monkeypatch, complete):
    monkeypatch.setattr(llm, 'OpenAI', lambda **_: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=complete))))


def extraction_case(key, text, *, review=False):
    return ({'id': 'audit', 'project': key, 'document': 'thesis', 'prompt': 'fixture', 'scope': {'mode': 'deep'}},
            {'page': 3, 'start': 22, 'end': 22 + len(text), 'text': text, 'review': review})


def test_literal_claims_use_only_the_anchor_selection_call(project, monkeypatch):
    client, key, path = project
    client.patch(path, json={'consent': True}).raise_for_status()
    previous_identity = llm.inference_identity()
    monkeypatch.setenv('LLM_REWRITE_CLAIMS', '0')
    assert llm.inference_identity() != previous_identity
    sentence = 'A acurácia medida na amostra aumentou 15%.'
    run, part = extraction_case(key, sentence)

    def complete(project_id, run_id, step, instruction, payload, schema, *, page):
        assert step == 'claims'
        return {'claims': [{'first_span': '1', 'last_span': '1', 'citation': ''}]}

    result, = extraction.draft_claims(run, part, complete=complete)
    assert result['claim'] == result['quote'] == sentence
    assert result['location']['start'] == 22


@given(st.lists(st.text(alphabet='abcdefghijklmnopqrstuvwxyzáéç .!?\n\t', min_size=0, max_size=36), max_size=95))
def test_spans_cover_every_nonwhite_character_without_overlap(fragments):
    text = ' '.join(fragments)
    ranges = list(excerpt_spans(text).values())
    assert len(ranges) <= MAX_EXCERPT_SPANS
    assert all(0 <= first < last <= len(text) and text[first:last].strip() for first, last in ranges)
    assert all(prior[1] <= current[0] for prior, current in zip(ranges, ranges[1:]))
    assert ''.join(''.join(text[first:last] for first, last in ranges).split()) == ''.join(text.split())


def test_partial_drafts_keep_four_usable_anchors_and_only_one_pending(project):
    client, key, path = project
    client.patch(path, json={'consent': True}).raise_for_status()
    text = ' '.join(f'A equipe observou a alteração número {i} na amostra.' for i in range(1, 6))
    run, part = extraction_case(key, text)

    def complete(*args, **kwargs):
        return {'claims': [{'first_span': ' S' + str(i) + ' ', 'last_span': i, 'claim': f'Alteração {i}', 'citation': ''}
                           for i in range(1, 5)] + [{'first_span': 5, 'last_span': '404', 'citation': ''}]}

    findings = extraction.draft_claims(run, part, complete=complete)
    assert len(findings) == 5
    assert [item['span_ids'] for item in findings] == [[str(i)] for i in range(1, 6)]
    assert [item.get('extraction_issue') for item in findings] == [None] * 4 + ['span_invalido']
    assert findings[-1]['quote'] == 'A equipe observou a alteração número 5 na amostra.'


def test_truncated_schema_uses_smaller_windows_and_local_offsets(project, monkeypatch, caplog):
    client, key, path = project
    client.patch(path, json={'consent': True}).raise_for_status()
    text = 'A acurácia medida na amostra aumentou 15%. O grupo controle apresentou resultados estáveis.'
    run, part = extraction_case(key, text)
    steps = []
    caplog.set_level('INFO')

    def complete(**kwargs):
        payload = json.loads(kwargs['messages'][1]['content'])
        assert kwargs['reasoning_effort'] == 'low'
        if 'thesis_excerpt' in payload:
            spans = payload['thesis_excerpt']
            steps.append(len(spans))
            if len(spans) > 1:
                return completion(None, finish='length')
            label = spans[0]['id']
            return completion(json.dumps({'claims': [{'first_span': label, 'last_span': label, 'citation': ''}]}))
        steps.append('rewrite')
        anchor, = payload['anchors']
        return completion('```json\n' + json.dumps({'claims': [{'id': anchor['id'], 'claim': anchor['quote']}]}) + '\n```')

    stub(monkeypatch, complete)
    results = extraction.draft_claims(run, part, complete=llm.call)
    assert steps == [2, 1, 'rewrite', 1, 'rewrite']
    assert [item['quote'] for item in results] == [item.strip() + '.' for item in text[:-1].split('.')]
    assert '"finish_reason":"length"' in caplog.text and '"reasoning_tokens":7' in caplog.text
    assert text not in caplog.text
    assert all(item.get('extraction_issue') is None for item in results)


def test_provider_tolerates_schema_rejection_and_classifies_truncation(project, monkeypatch):
    client, key, path = project
    client.patch(path, json={'consent': True}).raise_for_status()
    requests = []

    def complete(**kwargs):
        requests.append(kwargs['response_format']['type'])
        if requests[-1] == 'json_schema':
            request = httpx.Request('POST', 'https://example.test/v1/chat/completions')
            response = httpx.Response(400, request=request)
            raise APIStatusError('unexpected format', response=response, body={'code': 'invalid_json_schema', 'param': 'response_format'})
        return completion('```json\n{"status":"ok"}\n```')

    stub(monkeypatch, complete)
    assert client.post(path + '/llm/check').json()['status'] == 'ok'
    assert requests == ['json_schema', 'json_object']
    stub(monkeypatch, lambda **_: completion('{"status":"ok"}', finish='length'))
    with pytest.raises(llm.Truncated):
        llm.call(key, 'external-run', 'claims', 'Teste', {}, llm.object_schema(status=llm.STRING))
    assert client.post(path + '/llm/check').json()['status'] == 'failed'
    document = client.post(path + '/text', json={'text': 'O estudo mediu os resultados ao final do ensaio.', 'name': 'Tese'}).json()['id']
    assert worker.process_once()
    assert client.post(path + '/audits', json={'document': document, 'context': 'Meu escopo'}).status_code == 409
    stub(monkeypatch, lambda **_: completion('{"status":"ok"}'))
    assert client.post(path + '/llm/check').json()['status'] == 'ok'
    assert client.post(path + '/audits', json={'document': document, 'context': 'Meu escopo'}).status_code == 202


def test_evidence_alignment_keeps_literal_pdf_offsets_and_preserves_numbers():
    text = 'A coeﬁciência do teste foi docu-\nmentada como 17,5% na amostra.'
    row = {'id': 'source', 'text': text, 'start': 21, 'document': 'article', 'name': 'Artigo', 'page': 3,
           'section': 'Métodos', 'printed': None, 'review': False, 'rerank_score': .61}
    provided = 'A coeficiência do teste foi documentada como 17,5% na amostra.'
    proof, = literal_evidence([Quote(chunk_id='source', quote=provided)], [row])
    assert proof['quote'] == text and proof['start'] == 21 and proof['end'] == 21 + len(text)
    assert proof['rerank_score'] == .61
    assert literal_evidence([Quote(chunk_id='source', quote=provided.replace('17,5%', '17,6%'))], [row]) is None


def test_grobid_numbered_doi_and_secondary_accented_reference():
    xml = b'''<TEI xmlns="http://www.tei-c.org/ns/1.0"><text><back><listBibl>
      <biblStruct><analytic><title>Measurement under fixed conditions</title><author><persName>Goncalves e Silva</persName></author></analytic>
        <monogr><imprint><date when="2024"/></imprint></monogr><idno type="DOI">10.1000/med</idno></biblStruct>
    </listBibl></back></text></TEI>'''
    _, bibliog = parse_xml(xml)
    corpus = [{'id': 'one', 'metadata': {'doi': '10.1000/med', 'title': 'Measurement under fixed conditions',
                                        'authors': 'Goncalves e Silva', 'year': 2024}}]
    assert resolve('[1]', bibliog, corpus) == ['one']
    assert resolve('(Lopes, 2001 apud Gonçalves e Silva et al., 2024)', bibliog, corpus) == ['one']
    passage = 'Segundo Gonçalves e Silva et al. (2024), o resultado persistiu durante o ensaio.'
    result = citation_preview([{'page': 2, 'text': passage, 'review': False}], bibliog, corpus)
    assert result['counts']['located'] == 1
    assert citation_key('Gonçalves e Silva et al., 2024') == citation_key('Goncalves e Silva et al. (2024)')


def test_ci_fallback_budget_over_120_annotated_synthetic_passages(project):
    client, key, path = project
    client.patch(path, json={'consent': True}).raise_for_status()
    subjects = ('a equipe do estudo histórico', 'os pacientes adultos', 'o ensaio de solo', 'os textos em inglês',
                'o arquivo da universidade', 'o grupo acompanhado')
    fallback = 0
    sample = 120
    for index in range(sample):
        text = f'No estudo {index}, {subjects[index % len(subjects)]} apresentou resultado mensurado de {index + 10} unidades.'
        run, part = extraction_case(key, text)

        def complete(project, run, name, prompt, payload, schema, **_):
            if name == 'claims':
                return {'claims': [{'first_span': '1', 'last_span': '1', 'citation': ''}]}
            if (index + 1) % 60 == 0:
                raise llm.InvalidJSON()
            return {'claims': [{'id': '0', 'claim': text}]}

        result, = extraction.draft_claims(run, part, complete=complete)
        assert result['quote'] == text and result['span_ids'] == ['1']
        fallback += bool(result.get('extraction_issue'))
    assert fallback == 2 and fallback / sample <= .02


def test_ambiguous_reference_is_kept_for_the_same_project_material(project):
    client, key, path = project
    source = 'O estudo observou diferenças na métrica (Gonçalves, 2024).'
    bibliography = 'Gonçalves, A. Primeiro estudo sobre medição. 2024.\nGonçalves, A. Segundo estudo sobre medição. 2024.'
    with db.db() as conn:
        conn.execute("INSERT INTO documents(id,project,kind,format,name,sha,status) VALUES (?,?,'analysis','txt','Tese','target','ready')",
                     ('target', key))
        conn.execute('INSERT INTO pages(document,number,text,review) VALUES (?,1,?,0)', ('target', source))
        conn.execute('INSERT INTO bibliographies VALUES (?,?)', ('target', bibliography))
        for article, title in [('first', 'Primeiro estudo sobre medição'), ('second', 'Segundo estudo sobre medição')]:
            conn.execute("""INSERT INTO documents(id,project,kind,format,name,sha,status,metadata)
                            VALUES (?,?,'article','pdf',?,?,'ready',?)""",
                         (article, key, title, article, db.dump({'title': title, 'year': 2024, 'authors': 'Gonçalves'})))
    route = path + '/documents/target/citations'
    ambiguous = client.get(route).raise_for_status().json()
    assert ambiguous['counts'] == {'located': 0, 'missing': 0, 'ambiguous': 1}
    assert {item['id'] for item in ambiguous['pending'][0]['candidates']} == {'first', 'second'}
    resolved = client.put(route, json={'citation': 'Gonçalves, 2024', 'article': 'second'}).raise_for_status().json()
    assert resolved['counts']['located'] == 1 and client.get(route).json() == resolved
    client.patch(path, json={'consent': True}).raise_for_status()
    queued = client.post(path + '/analysis', json={'document': 'target'}).raise_for_status().json()
    with db.db() as conn:
        scope = json.loads(conn.execute('SELECT scope FROM audits WHERE id=?', (queued['id'],)).fetchone()[0])
    assert scope['citation_choices'] == {'goncalves 2024': 'second'}


def test_parallel_audit_keeps_ordered_progress_after_a_failed_earlier_part(project, monkeypatch):
    from threading import Barrier

    client, key, path = project
    client.patch(path, json={'consent': True}).raise_for_status()
    document = client.post(path + '/text', json={'text': 'Primeiro trecho do teste de concorrência.\n\nSegundo trecho usado como controle.',
                                                'name': 'Tese'}).raise_for_status().json()['id']
    assert worker.process_once()
    audit = client.post(path + '/audits', json={'document': document, 'context': 'Execução paralela'}).raise_for_status().json()['id']
    monkeypatch.setenv('AUDIT_CONCURRENCY', '2')
    sync = Barrier(2, timeout=5)
    completed = []

    def part(run, entry, *_):
        sync.wait()
        if entry['part'] == 0:
            raise llm.ProviderError('Erro controlado do provedor')
        completed.append(entry['part'])

    monkeypatch.setattr(worker, 'process_part', part)
    assert worker.process_once()
    status = client.get(f'/audits/{audit}').raise_for_status().json()
    assert completed == [1] and status['next_part'] == 0
    assert status['status'] == 'paused' and status['error_code'] == 'falha_provedor'


@pytest.mark.parametrize(('marker', 'author'), [
    ('OPAS, 2020', 'Organização Pan-Americana da Saúde'), ('PAHO, 2020', 'OPAS'),
    ('Organização Pan-Americana de Saúde, 2020', 'OPAS'), ('OPAS, 2020', 'Pan American Health Organization'),
    ('OPAS (2020)', 'Organización Panamericana de la Salud'), ('PAHO (2020)', 'Organização Pan-Americana da Saúde'),
    ('OMS, 2020', 'Organização Mundial da Saúde'), ('WHO, 2020', 'OMS'),
    ('OMS (2020)', 'World Health Organization'), ('World Health Organization (2020)', 'OMS'),
    ('Organización Mundial de la Salud, 2020', 'WHO'), ('Organização Mundial de Saúde (2020)', 'OMS'),
    ('MS, 2020', 'Ministério da Saúde'), ('Ministério da Saúde, 2020', 'MS'),
    ('MS (2020)', 'Brasil. Ministério da Saúde'), ('MS (2020)', 'Ministry of Health'),
    ('Gonçalves, 2020', 'Goncalves'), ('Gonçalves et al., 2020', 'Goncalves'),
    ('Gonçalves et al. (2020)', 'Goncalves'), ('Goncalves, 2020', 'Gonçalves'),
    ('Gonçalves e Silva, 2020', 'Goncalves e Silva'), ('Goncalves e Silva (2020)', 'Gonçalves e Silva'),
    ('São Bento et al., 2020', 'Sao Bento'), ('Sao Bento, 2020', 'São Bento'),
    ('Ávila-Santos, 2020', 'Avila-Santos'), ('Sá-Teixeira (2020)', 'Sa-Teixeira'),
    ('(Souza, 2018 apud Gonçalves, 2020)', 'Goncalves'), ('Pires (2018) apud OPAS (2020)', 'Pan American Health Organization'),
    ('Pires, 2014 apud MS, 2020', 'Ministério da Saúde'), ('Santos, 2003 apud OMS, 2020', 'World Health Organization'),
])
def test_citation_variants(marker, author):
    corpus = [{'id': 'good', 'metadata': {'authors': author, 'year': 2020}},
              {'id': 'other', 'metadata': {'authors': 'Barbosa', 'year': 2020}}]
    assert resolve(marker, f'{author}, 2020. Análise sobre o tema.', corpus) == ['good']


def test_bibliography_reports_missing_unused_and_year_or_spelling_mismatches():
    parts = [{'page': 2, 'review': False, 'text': 'Os estudos (Ferreira, 2021; Magalhaes, 2020; Vilella, 2018) revisaram as medidas.'}]
    bibliography = 'Ferreira, 2020. Ensaio de métodos.\nMagalhães, 2020. Estudos de medidas.\nVilela, 2018. Resultados.\nLopes, 2017. Título não citado.'
    facts = citation_preview(parts, bibliography, [])['bibliography']
    assert facts['missing_count'] == 2 and facts['unused_count'] == 3
    assert {item['suggestion'] for item in facts['mismatches']} == {'Ferreira, 2020', 'Vilela, 2018'}


def test_missing_cited_source_never_uses_a_complementary_article_as_a_verdict(monkeypatch):
    from thesys import deep_analysis

    related = {'document': 'other', 'format': 'pdf', 'page': 1, 'name': 'Outro artigo'}
    monkeypatch.setattr(deep_analysis, 'retrieve', lambda *args, **kwargs: [related])
    monkeypatch.setattr(deep_analysis, 'compare_batch', lambda *args, **kwargs: pytest.fail('Outro artigo foi enviado ao juiz'))
    finding = deep_analysis.analyze_claim({'project': 'x', 'bibliography': '', 'corpus': [{'id': 'other', 'metadata': {}}]},
                                         {'claim': 'O grupo melhorou.', 'quote': 'O grupo melhorou (Silva, 2020).', 'citation': 'Silva, 2020'})
    assert finding['verdict'] == 'fonte não disponível' and finding['complementary'] == [related] and not finding['evidence']


def test_indeterminate_without_literal_evidence_keeps_the_models_specific_reason(monkeypatch):
    from thesys import comparison

    row = {'id': 'known', 'text': 'Este estudo não informa os resultados do subgrupo.'}
    rationale = 'A fonte não apresenta os resultados para o subgrupo de crianças citado na afirmação.'
    monkeypatch.setattr(comparison, 'cached_response', lambda *args: ('key', None))
    monkeypatch.setattr(comparison, 'save_response', lambda *args: None)
    monkeypatch.setattr(comparison, 'call', lambda *args, **kwargs: {
        'verdict': 'indeterminada', 'evidence': [], 'rationale': rationale, 'recommendation': 'Consulte a tabela suplementar.',
        'needs_review': True, 'issue_types': [], 'missing_information': ['resultados para crianças'],
        'scope_checks': {'population': 'incerto', 'measure': 'direto', 'conditions': 'incerto', 'result_form': 'outro'},
    })
    run = {'project': 'x', 'id': 'r', 'prompt': 'test'}
    result = comparison.compare_batch(run, 'As crianças apresentaram melhora.', [row], purpose='deep_analysis')
    assert result['verdict'] == 'indeterminada' and result['rationale'] == rationale and result['evidence'] == []


def test_64_span_windows_split_and_overlap_does_not_duplicate_claims(project, monkeypatch):
    from thesys import segmentation

    client, key, path = project
    client.patch(path, json={'consent': True}).raise_for_status()
    monkeypatch.setattr(segmentation, 'MAX_EXCERPT_SPANS', 64)
    text = ' '.join(f'A medida {i} apresentou valores comparáveis ao grupo de referência.' for i in range(1, 65))
    run, part = extraction_case(key, text)
    sizes = []

    def complete(project, run, name, instruction, payload, schema, **_):
        rows = payload['thesis_excerpt']
        sizes.append(len(rows))
        if len(rows) > 4:
            raise llm.Truncated()
        return {'claims': [{'first_span': row['id'], 'last_span': row['id'], 'claim': row['text'], 'citation': ''} for row in rows]}

    results = extraction.draft_claims(run, part, complete=complete)
    assert len(results) == 64 and len({row['claim_id'] for row in results}) == 64
    assert max(sizes) == 16 and any(size == 4 for size in sizes)
    assert not any(row.get('extraction_issue') for row in results)


def test_calibration_holds_out_whole_gold_groups_and_rejects_an_unlabeled_sample():
    from thesys.calibration import expected_error, fit_calibration, lookup

    observed = [{'group': str(group), 'score': 55 if index < 10 else 80,
                 'correct': index < 5 or 10 <= index < 22}
                for group in range(6) for index in range(25)]
    result = fit_calibration(observed)
    assert result['sample'] == 150 and result['holdout'] == 50
    assert result['ece'] == pytest.approx(0) and lookup(result['mapping'], 55) == .5
    assert lookup(result['mapping'], 80) == .8
    assert expected_error([(.6, True), (.6, False)]) == pytest.approx(.1)
    with pytest.raises(ValueError):
        fit_calibration(observed[:75])


def test_reference_doi_check_compares_registered_title_without_sending_thesis(project, monkeypatch):
    client, key, path = project
    with db.db() as conn:
        conn.execute("INSERT INTO documents(id,project,kind,format,name,sha,status) VALUES (?,?,'analysis','txt','Tese','thesis','ready')",
                     ('thesis', key))
        conn.execute('INSERT INTO bibliographies VALUES (?,?)', ('thesis', 'Autor, 2020. Título correto do artigo. 10.1234/abc'))

    def lookup(doi, library):
        assert doi == '10.1234/abc' and library == {}
        return {'status': 'found', 'comparison': [{'field': 'title', 'registered': 'Título correto do artigo'}]}

    monkeypatch.setattr(api, 'lookup_crossref', lookup)
    route = path + '/documents/thesis/citations/doi'
    assert client.get(route, params={'doi': '10.1234/abc'}).raise_for_status().json()['status'] == 'match'
    assert client.get(route, params={'doi': '10.9999/foreign'}).status_code == 422


def test_third_reading_breaks_tie_only_when_corresponding_scope_and_document_agree(monkeypatch):
    from thesys import deep_analysis

    original = 'A acurácia dos adultos subiu 15% depois da intervenção.'
    support = {'document': 'a', 'quote': 'O grupo adulto teve aumento de 15%.'}
    conflict = {'document': 'a', 'quote': 'O grupo adulto teve aumento de 7%.'}
    row = {'id': 'passage', 'document': 'a', 'text': support['quote'], 'start': 0, 'end': 40, 'review': False,
           'format': 'pdf', 'name': 'Fonte', 'page': 1}
    attempts = []

    def compare(*args, second_reading, **options):
        attempts.append((second_reading, options.get('tiebreak', False)))
        verdict = 'contraditória' if len(attempts) == 1 else 'sustentada'
        return {'verdict': verdict, 'evidence': [conflict if len(attempts) == 1 else support], 'scope_match': 'direto',
                'rationale': 'A fonte contém valores comparáveis.', 'needs_review': False, 'missing_information': []}

    monkeypatch.setattr(deep_analysis, 'retrieve', lambda *args, **kwargs: [row])
    monkeypatch.setattr(deep_analysis, 'compare_batch', compare)
    result = deep_analysis.analyze_claim({'project': 'p', 'corpus': [{'id': 'a', 'metadata': {'authors': 'Silva', 'year': 2020}}], 'bibliography': ''},
                                          {'claim': original, 'quote': original, 'citation': '(Silva, 2020)'})
    assert attempts == [(False, False), (True, False), (False, True)]
    assert result['verdict'] == 'sustentada' and len(result['readings']) == 3 and result['evidence'] == [support]
