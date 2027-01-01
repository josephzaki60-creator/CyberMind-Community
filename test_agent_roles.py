import unittest

from cm_roles import get_role, list_roles, validate_handoff


class AgentRoleContractTests(unittest.TestCase):
    def test_five_static_roles_are_registered(self):
        self.assertEqual({r['role_id'] for r in list_roles()},
                         {'planner', 'researcher', 'security_analyst', 'verifier', 'report_writer'})

    def test_profiles_are_detached_from_registry(self):
        profile = get_role('planner')
        profile['prohibited'].clear()
        self.assertTrue(get_role('planner')['prohibited'])

    def test_unknown_role_fails_closed(self):
        with self.assertRaises(ValueError): get_role('root')

    def test_handoff_requires_declared_outputs(self):
        result = validate_handoff('verifier', {'verification_status': 'passed'})
        self.assertFalse(result['valid'])
        self.assertIn('integrity_errors', result['missing_outputs'])

    def test_complete_handoff_grants_no_authority(self):
        result = validate_handoff('planner', {
            'goals': [], 'task_dependencies': [], 'review_questions': []
        })
        self.assertTrue(result['valid'])
        self.assertEqual(result['authority'], 'none')

    def test_non_object_handoff_rejected(self):
        with self.assertRaises(ValueError): validate_handoff('planner', [])

if __name__ == '__main__': unittest.main()
