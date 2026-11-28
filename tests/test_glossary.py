import unittest
from glossary import TERMS, find_terms, rewrite_query
from retrieval import SearchIndex, _surface_tokens

class GlossaryTests(unittest.TestCase):
    def test_exact_terms_and_unrelated_words(self):
        found = {item['term']: item['meaning'] for item in find_terms('РП и АП согласуют SLA по договору; ПО и SS.')}
        self.assertEqual(found['РП'], 'Руководитель проекта')
        self.assertEqual(found['АП'], 'Администратор проекта')
        self.assertEqual(found['SS'], 'Solution Sales')
        self.assertEqual(found['ПО'], 'Программное обеспечение')
        self.assertEqual(find_terms('найти по договору'), [])

    def test_paired_abbreviations_and_boundaries(self):
        found = {item['term'] for item in find_terms('КС-2, КС-3; КСУП и ИСУП; TSS')}
        self.assertEqual(found, {'КС-2','КС-3','КСУП','ИСУП','TSS'})
        self.assertEqual(find_terms('РПП'), [])
        self.assertEqual(TERMS['RFI'], 'Request for Information')

    def test_role_names_are_rewritten_without_touching_other_terms(self):
        result, replacements = rewrite_query('Кто согласует смету с руководителем проекта?')
        self.assertEqual(result, 'Кто согласует смету с РП?')
        self.assertEqual(replacements, {'руководителем проекта':'РП'})
        self.assertEqual(rewrite_query('Как работает проектная система?')[1], {})
        self.assertEqual(rewrite_query('Кто такой руководитель сервисного проекта?')[1], {'руководитель сервисного проекта':'РСП'})

    def test_short_roles_are_indexed_and_common_preposition_is_not(self):
        self.assertEqual(_surface_tokens('РП по ПО'), ['рп', 'по'])
        index = SearchIndex([{'id':'role','name':'role.txt','text':'РП согласует договор с заказчиком.'},
                             {'id':'other','name':'other.txt','text':'Юрист согласует договор с заказчиком.'}])
        self.assertEqual([hit['document_id'] for hit in index.search('Кто согласует договор РП?')], ['role'])

if __name__ == '__main__':
    unittest.main()
