import io
from pathlib import Path
import unittest
from unittest.mock import patch
import zipfile

from retrieval import MAX_DOCX_XML_SIZE, SearchIndex, extract_text, numbered_citations, search, strip_query_wrapper


class ExtractionTests(unittest.TestCase):
    def test_text_encodings(self):
        expected = 'Агентский договор'
        self.assertEqual(extract_text('a.txt', expected.encode()), expected)
        self.assertEqual(extract_text('a.md', expected.encode('cp1251')), expected)

    def test_docx(self):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, 'w') as doc:
            doc.writestr('word/document.xml', '''<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Договор подписывает директор.</w:t></w:r></w:p></w:body></w:document>''')
        self.assertEqual(extract_text('a.docx', stream.getvalue()), 'Договор подписывает директор.')

    def test_bad_and_unsupported_files(self):
        for name, contents in [('a.docx', b'bad'), ('a.txt', b''), ('a.txt', b'a\x00b'), ('a.pdf', b'%PDF')]:
            with self.subTest(name=name, contents=contents), self.assertRaises(ValueError):
                extract_text(name, contents)

    def test_reject_xml_entities(self):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, 'w') as doc:
            doc.writestr('word/document.xml', b'<!DOCTYPE x [<!ENTITY a "text">]><x>&a;</x>')
        with self.assertRaises(ValueError):
            extract_text('a.docx', stream.getvalue())
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, 'w') as doc:
            doc.writestr('word/document.xml', '<!DOCTYPE x [<!ENTITY a "text">]><x>&a;</x>'.encode('utf-16'))
        with self.assertRaises(ValueError):
            extract_text('a.docx', stream.getvalue())

    def test_expansion_limit(self):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, 'w', zipfile.ZIP_DEFLATED) as doc:
            doc.writestr('word/document.xml', b'A' * (MAX_DOCX_XML_SIZE + 1))
        with self.assertRaises(ValueError):
            extract_text('a.docx', stream.getvalue())


class SearchTests(unittest.TestCase):
    def setUp(self):
        self.docs = [
            {'id': 'sign', 'name': 'agent.txt', 'text': 'Агентский договор подписывает генеральный директор либо лицо по доверенности.'},
            {'id': 'hr', 'name': 'hr.txt', 'text': 'Трудовой договор подписывает руководитель отдела кадров.'},
            {'id': 'term', 'name': 'termination.txt', 'text': 'Агентский договор расторгает юрист после согласования.'},
            {'id': 'storage', 'name': 'storage.txt', 'text': 'Договор хранит юрист в архиве.'},
        ]

    def test_search_and_reusable_index_match(self):
        query = 'Кто подписывает агентские договоры?'
        self.assertEqual(search(query, self.docs), SearchIndex(self.docs).search(query))
        self.assertEqual(search(query, self.docs)[0]['document_id'], 'sign')

    def test_citations_are_literal_numbered_paragraphs(self):
        text = ('3.1. Агентский договор подписывает директор.\nПри наличии доверенности подписывает представитель.\n\n'
                '3.2. Согласование проводит юрист.\n\nДата редакции 2026.11.26. Согласно пункту 7.1 решение принято.')
        citations = numbered_citations(text)
        self.assertEqual([item['number'] for item in citations], ['3.1', '3.2'])
        self.assertIn('При наличии доверенности', citations[0]['quote'])
        for item in citations:
            self.assertIn(item['quote'], text)

    def test_citations_do_not_infer_dates_or_inline_references(self):
        text = '2026.11.26. Вступление в силу.\n\nСогласно п. 8.4 директор подписывает договор.\n\n1. Обычный список без подпункта.'
        self.assertEqual(numbered_citations(text), [])

    def test_search_returns_numbered_evidence_without_invented_text(self):
        doc = {'id': 'x', 'name': 'x', 'text': '8.4. Агентский договор подписывает генеральный директор.\n\n8.5. При отсутствии доверенности подписание невозможно.'}
        results = SearchIndex([doc]).search('Кто подписывает агентский договор?')
        self.assertTrue(results)
        self.assertEqual([c['number'] for c in results[0]['citations']], ['8.4', '8.5'])
        for citation in results[0]['citations']:
            self.assertIn(citation['quote'], results[0]['text'])

    def test_long_numbered_paragraph_can_be_split_without_changing_quote(self):
        text = '8.4. Агентский договор подписывает директор. ' + ('Дополнительное условие действительно. ' * 35)
        results = SearchIndex([{'id': 'x', 'name': 'x', 'text': text}]).search('Кто подписывает агентский договор?')
        citation = results[0]['citations'][0]
        self.assertEqual(citation['number'], '8.4')
        self.assertIn(citation['quote'], text)
        self.assertTrue(results[0]['context']['after'])

    def test_typo_correction_work_is_bounded_for_long_unknown_queries(self):
        index = SearchIndex(self.docs)
        # Letter-only tokens trigger the typo candidate generator.
        query = ' '.join('абракадабра' + chr(ord('а') + i) for i in range(20))
        with patch('retrieval._one_edit_candidate', return_value=None) as correct:
            index.search(query)
        self.assertEqual(correct.call_count, 8)

    def test_polite_question_prefix_does_not_obscure_the_retrieval_query(self):
        question = 'Кто подписывает агентский договор?'
        index = SearchIndex(self.docs)
        for wrapper in ('Покажите информацию по вопросу: ', 'Найдите информацию по вопросу: '):
            self.assertEqual(index.search(wrapper + question), index.search(question))
        self.assertEqual(strip_query_wrapper('Кто сохраняет информацию по вопросу: архив?'), 'Кто сохраняет информацию по вопросу: архив?')

    def test_polite_wrappers_do_not_remove_conditions_or_negation(self):
        cases = {
            'Уточните, кто не подписывает агентский договор в регламенте?': 'кто не подписывает агентский договор?',
            'Помогите узнать: при каком условии подписывают договор по процессу?': 'при каком условии подписывают договор?',
            'Объясните, кто подписывает договор для проекта?': 'кто подписывает договор для проекта?',
            'Кто объясняет условия в регламенте после заседания?': 'Кто объясняет условия в регламенте после заседания?',
        }
        for original, expected in cases.items():
            with self.subTest(original=original):
                self.assertEqual(strip_query_wrapper(original), expected)

    def test_sign_vs_terminate(self):
        results = search('Кто расторгает агентский договор?', self.docs)
        self.assertEqual([r['document_id'] for r in results], ['term'])
        self.assertEqual(search('Кто расторгает агентский договор?', [self.docs[0]]), [])

    def test_coordinated_contract_types_search_each_source(self):
        index = SearchIndex(self.docs)
        for question in ('Кто подписывает агентский и трудовой договоры?',
                         'Кто подписывает трудовой и агентский договоры?'):
            with self.subTest(question=question):
                self.assertEqual({r['document_id'] for r in index.search(question)}, {'sign', 'hr'})
        self.assertEqual([r['document_id'] for r in SearchIndex(self.docs[:1]).search('Кто подписывает агентский и трудовой договоры?')], ['sign'])

    def test_destroy_action_is_distinct_and_absence_is_not_evidence(self):
        missing = [{'id': 'missing', 'name': 'missing', 'text': 'Информация о порядке уничтожения договоров в этом регламенте отсутствует. Подписанный договор хранит юрист в архиве.'}]
        self.assertEqual(search('Кто уничтожает договоры в архиве?', missing), [])
        present = [{'id': 'actual', 'name': 'actual', 'text': 'Сотрудник архива уничтожает договоры после окончания срока хранения.'}]
        self.assertEqual([r['document_id'] for r in search('Кто уничтожает договоры?', present)], ['actual'])
        self.assertEqual(search('Кто уничтожает договоры?', self.docs), [])

    def test_required_terms_and_partial_matches(self):
        index = SearchIndex(self.docs)
        self.assertEqual([hit['document_id'] for hit in index.search('Кто подписывает агентский договор?')], ['sign'])
        self.assertEqual(index.search('Кто подписывает агентский договор в 2038 году?'), [])
        # With no mandatory action/concept/year, partial word overlap remains eligible.
        self.assertIn('storage', [hit['document_id'] for hit in index.search('юрист архив')])

    def test_action_related_synonym(self):
        results = search('Кто ставит подпись под агентским договором?', self.docs)
        self.assertEqual(results[0]['document_id'], 'sign')
        self.assertEqual(search('Кто отвечает за хранение договора?', [self.docs[3]])[0]['document_id'], 'storage')

    def test_domain_vocabulary(self):
        results = search('Кто подписывает посредническое соглашение?', self.docs)
        self.assertEqual(results[0]['document_id'], 'sign')

    def test_mismatched_action_is_not_signing(self):
        self.assertFalse(search('Кто визирует агентский договор?', [self.docs[0]]))

    def test_numbers_require_match(self):
        self.assertFalse(search('Кто подписал агентский договор в 2020 году?', [self.docs[0]]))

    def test_unrelated_topic_is_empty(self):
        self.assertFalse(search('Как уволить сотрудника?', [self.docs[0]]))
        self.assertFalse(search('Как работает квантовый реактор?', self.docs))

    def test_distinct_words_with_similar_prefix_do_not_match(self):
        docs = [{'id': 'x', 'name': 'x', 'text': 'Руководитель утверждает отпуск.'}]
        self.assertFalse(search('Кто руководит космической программой?', docs))

    def test_equipment_return_and_issue_synonyms(self):
        docs = [{'id': 'equipment', 'name': 'оборудование', 'text': 'ИТ-отдел организует выдачу рабочего ноутбука. Сотрудник возвращает ноутбук в ИТ-отдел.'}]
        self.assertEqual(search('Кто выдает рабочий компьютер?', docs)[0]['document_id'], 'equipment')
        self.assertEqual(search('Куда вернуть ноутбук?', docs)[0]['document_id'], 'equipment')

    def test_salary_and_vacation_do_not_imply_payment(self):
        docs = [{'id': 'vacation', 'name': 'отпуск', 'text': 'Сотрудник подает заявление на отпуск руководителю.'}]
        self.assertEqual(search('Кто оплачивает отпуск сотрудника?', docs), [])

    def test_action_and_contract_type_in_different_sentences(self):
        docs = [{'id': 'agency', 'name': 'агентский', 'text': 'Агентский договор подписывает директор. Не применяется к трудовому договору.'},
                {'id': 'employment', 'name': 'трудовой', 'text': 'Трудовой договор подписывает руководитель отдела кадров.'}]
        self.assertEqual([r['document_id'] for r in search('Кто подписывает трудовой договор?', docs)], ['employment'])

    def test_passive_signing_and_adjective(self):
        signed = [{'id': 'x', 'name': 'x', 'text': 'Агентский договор подписан директором.'}]
        stored = [{'id': 'y', 'name': 'y', 'text': 'Подписанный агентский договор хранится в архиве.'}]
        self.assertTrue(search('Кто подписывает агентский договор?', signed))
        self.assertFalse(search('Кто подписывает агентский договор?', stored))

    def test_deleted_document_not_in_new_snapshot(self):
        idx = SearchIndex(self.docs)
        self.assertTrue(idx.search('Кто подписывает агентский договор?'))
        updated_idx = SearchIndex(self.docs[1:])
        self.assertFalse(updated_idx.search('Кто подписывает агентский договор?'))

    def test_account_creation_matches_both_common_phrasings(self):
        docs = [{'id': 'it', 'name': 'it', 'text': 'ИТ-отдел создает учетную запись новому сотруднику.'}]
        self.assertEqual(search('Кто заводит аккаунт работнику?', docs)[0]['document_id'], 'it')
        reverse = [{'id': 'it', 'name': 'it', 'text': 'ИТ-отдел заводит аккаунт работнику.'}]
        self.assertEqual(search('Кто создает учетную запись сотруднику?', reverse)[0]['document_id'], 'it')

    def test_unknown_account_action_is_not_implied_by_creation(self):
        docs = [{'id': 'it', 'name': 'it', 'text': 'ИТ-отдел создает учетную запись новому сотруднику.'}]
        self.assertEqual(search('Кто удаляет учетную запись сотрудника?', docs), [])
        docs = [{'id': 'it', 'name': 'it', 'text': 'Служба блокирует телефон после потери.'}]
        self.assertEqual(search('Кто восстанавливает телефон после потери?', docs), [])
        reverse = [{'id': 'it', 'name': 'it', 'text': 'ИТ-отдел удаляет учетную запись сотрудника.'}]
        self.assertEqual(search('Кто создает учетную запись сотрудника?', reverse), [])

    def test_context_neighbors_stay_with_original_input_section(self):
        before = 'Предыдущий абзац: ' + 'раздел ' * 95
        matching = 'Финансовый отдел согласует бюджет командировки. ' + 'текст ' * 100
        after = 'Следующий абзац: ' + 'условия ' * 80
        other = 'Другой документ. ' + 'отдельный ' * 75
        documents = [
            {'id': 'document:page-1', 'name': 'doc', 'text': '\n\n'.join([before, matching, after])},
            {'id': 'document:page-2', 'name': 'doc', 'text': other},
        ]
        result = search('Кто согласует бюджет командировки?', documents)[0]
        self.assertIn('Финансовый отдел', result['text'])
        self.assertIn('Предыдущий абзац', result['context']['before'])
        self.assertIn('Следующий абзац', result['context']['after'])
        self.assertNotIn('Другой документ', str(result['context']))

        first = search('Предыдущий абзац', documents)[0]
        self.assertEqual(first['context']['before'], '')
        last = search('Следующий абзац', documents)[0]
        self.assertEqual(last['context']['after'], '')

    def test_unrelated_negation_and_prohibition(self):
        time_clause = [{'id': 't', 'name': 't', 'text': 'Директор не позднее среды подписывает агентский договор.'}]
        self.assertTrue(search('Кто подписывает агентский договор?', time_clause))
        prohibition = [{'id': 'p', 'name': 'p', 'text': 'Юристу запрещено подписывать агентский договор.'}]
        self.assertEqual(search('Кто подписывает агентский договор?', prohibition), [])
        self.assertTrue(search('Кто не подписывает агентский договор?', prohibition))

    def test_negation_from_previous_sentence_does_not_cross_boundary(self):
        docs = [{'id': 'x', 'name': 'x', 'text': 'Прежний регламент не действует. Директор подписывает агентский договор.'}]
        self.assertTrue(search('Кто подписывает агентский договор?', docs))

    def test_polarity_and_contract_type_must_match_in_same_sentence(self):
        docs = [{'id': 'both', 'name': 'both', 'text':
                 'Директор не подписывает агентский договор. Директор подписывает трудовой договор.'}]
        self.assertEqual(search('Кто подписывает агентский договор?', docs), [])
        self.assertTrue(search('Кто подписывает трудовой договор?', docs))
        self.assertTrue(search('Кто не подписывает агентский договор?', docs))

    def test_single_typo_in_query_terms(self):
        docs = [{'id': 'it', 'name': 'it', 'text': 'Агентский договор подписывает генеральный директор.'}]
        for query in ['Кто подписывет агентский договор?', 'Кто подписывает агенский договор?',
                      'Кто подписывает агентский догвор?']:
            with self.subTest(query=query):
                self.assertEqual(search(query, docs)[0]['document_id'], 'it')

    def test_do_not_cross_distinct_or_negated_actions(self):
        docs = [{'id': 'neg', 'name': 'n', 'text': 'Генеральный директор не подписывает агентский договор.'}]
        self.assertEqual(search('Кто подписывает агентский договор?', docs), [])
        self.assertEqual(search('Кто не подписывает агентский договор?', docs)[0]['document_id'], 'neg')
        docs2 = [{'id': 'other', 'name': 'o', 'text': 'Генеральный директор подписывает агентский договор.'}]
        self.assertEqual(search('Кто не подписывает агентский договор?', docs2), [])
        self.assertEqual(search('Кто расторгает агентский договор?', docs2), [])

    def test_do_not_guess_ambiguous_single_edit(self):
        docs = [{'id': 'one', 'name': 'a', 'text': 'Срок карты указан в системе.'},
                {'id': 'two', 'name': 'b', 'text': 'Срок парты указан в системе.'}]
        # "марты" is one substitution from both "карты" and "парты".
        self.assertEqual(search('Срок марты', docs), [])

    def test_misspelled_contract_type_does_not_match_different_type(self):
        docs = [{'id': 'hr', 'name': 'hr', 'text': 'Трудовой договор подписывает директор.'}]
        self.assertEqual(search('Кто подписывает агенский договор?', docs), [])

    def test_misspelled_wrong_action_does_not_match_other_action(self):
        docs = [{'id': 'it', 'name': 'it', 'text': 'ИТ-отдел создает учетную запись сотрудника.'}]
        self.assertEqual(search('Кто удлаяет учетную запись сотрудника?', docs), [])

    def test_no_match_if_negative_claim_lacks_negation(self):
        docs = [{'id': 'yes', 'name': 'yes', 'text': 'Директор подписывает агентский договор.'}]
        self.assertEqual(search('Кто не подписывает агентский договор?', docs), [])

    def test_unknown_and_opposite_actions_are_not_inferred(self):
        docs = [{'id': 'task', 'name': 'task', 'text': 'Руководитель согласует заявку на лицензию.'}]
        self.assertEqual(search('Кто отменяет заявку на лицензию?', docs), [])
        expenses = [{'id': 'expenses', 'name': 'expenses', 'text': 'Начальник утверждает командировочные расходы.'}]
        self.assertEqual(search('Кто отклоняет командировочные расходы?', expenses), [])
        rejected = [{'id': 'no', 'name': 'no', 'text': 'Начальник отклоняет командировочные расходы.'}]
        self.assertTrue(search('Кто отклоняет командировочные расходы?', rejected))

    def test_a_claim_of_absent_information_is_not_an_answer(self):
        docs = [{'id': 'backup', 'name': 'backup', 'text':
                 'Администратор создает резервную копию базы. Удаление архивных копий не описано.'}]
        self.assertEqual(search('Кто удаляет резервные копии базы?', docs), [])
        docs = [{'id': 'backup', 'name': 'backup', 'text': 'Архивные копии удаляет администратор.'}]
        self.assertTrue(search('Кто удаляет архивные копии?', docs))

    def test_temporary_and_permanent_are_not_interchangeable(self):
        docs = [{'id': 'badge', 'name': 'badge', 'text': 'Постоянный пропуск посетителю оформляет служба безопасности.'}]
        self.assertEqual(search('Кто оформляет временный пропуск посетителю?', docs), [])
        self.assertTrue(search('Кто оформляет постоянный пропуск посетителю?', docs))

    def test_limits(self):
        self.assertEqual(search('договор', self.docs, limit=0), [])
        self.assertEqual(len(search('договор', self.docs, limit=1)), 1)
        self.assertEqual(search('', self.docs), [])


if __name__ == '__main__':
    unittest.main()
