from django.contrib.auth.models import User
from django.test import TestCase, modify_settings
from django.urls import reverse


@modify_settings(
    MIDDLEWARE={'remove': ['adminconsole.middleware.RequireOTPMiddleware']}
)
class JuntagricoVersionAdminTests(TestCase):
    def setUp(self):
        admin_user = User.objects.create_superuser(
            'admin', 'admin@example.com', 'password'
        )
        self.client.force_login(admin_user)

    def test_changelist_shows_update_versions_button(self):
        response = self.client.get(
            reverse('admin:adminconsole_juntagricoversion_changelist')
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Update Versions')
        self.assertContains(response, reverse('update-juntagrico-versions'))
