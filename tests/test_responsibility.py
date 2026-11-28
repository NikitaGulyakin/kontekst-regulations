import unittest

from responsibility import subcontract_responsibility


class ResponsibilityTests(unittest.TestCase):
    def setUp(self):
        self.ref = {'point':'3.7', 'quote':'3.7. За заключение договоров с субподрядчиками отвечает координатор.'}
        self.q = 'Кто отвечает за договор с субподрядчиком?'
        self.dept = 'Дирекция ИБ'

    def test_role_and_point_come_from_the_supplied_revision(self):
        for name in ('координатор', 'администратор проекта'):
            ref = dict(self.ref, quote=self.ref['quote'].replace('координатор', name))
            result = subcontract_responsibility(self.q, [ref], self.dept)
            self.assertEqual(result['claims'][0]['text'], ref['quote'].removeprefix('3.7. '))
            self.assertEqual(result['claims'][0]['references'], [ref])

    def test_conflicting_or_conditional_assignments_require_review(self):
        other = {'point':'4.1','quote':'4.1. При замене за заключение договоров с субподрядчиками отвечает помощник.'}
        for refs in ([self.ref,other], [other], [self.ref,dict(self.ref,point='5.3')]):
            self.assertIsNone(subcontract_responsibility(self.q,refs,self.dept))

    def test_department_scope_and_task_are_required(self):
        for q,dept in ((self.q,''), ('Кто подписывает договор с субподрядчиком?',self.dept),
                       (self.q.replace('договор', 'оплату договора'),self.dept),
                       (self.q.replace('договор', 'подписание договора'),self.dept),
                       (self.q.replace('Кто', 'Кто в Технической дирекции'),self.dept),
                       (self.q.replace('?', ' после расторжения?'),self.dept)):
            self.assertIsNone(subcontract_responsibility(q,[self.ref],dept))
