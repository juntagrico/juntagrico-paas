import re
from datetime import timedelta
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import User
from django.core import mail
from django.test import Client, TestCase, modify_settings, override_settings
from django.urls import reverse
from django.utils import timezone

from adminconsole.models import App, AppAccess, AppEnv, AppInvitation, Domain


@modify_settings(
    MIDDLEWARE={'remove': ['adminconsole.middleware.RequireOTPMiddleware']}
)
@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
class AppAccessTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(
            'owner', email='owner@example.com', password='owner-password'
        )
        self.app = App.objects.create(
            name='shared-app',
            port=8010,
            git_clone_url='https://github.com/example/repo.git',
            git_branch='main',
            user=self.owner,
        )
        self.owner_client = Client()
        self.owner_client.force_login(self.owner)

    def send_invitation(self, email, **permissions):
        response = self.owner_client.post(
            reverse('app-access', args=[self.app.id]),
            {'email': email, **permissions},
        )
        self.assertRedirects(
            response,
            reverse('app-access', args=[self.app.id]),
            fetch_redirect_response=False,
        )
        invitation = AppInvitation.objects.get(app=self.app, email=email.casefold())
        token = re.search(r'/invite/([^/\s]+)/', mail.outbox[-1].body).group(1)
        return invitation, reverse('app-invite-accept', args=[token])

    def test_invited_user_can_create_account_and_accept_once(self):
        invitation, invitation_url = self.send_invitation(
            'Collaborator@example.com',
            can_deploy='on',
            can_export='on',
            can_manage_domains='on',
            can_manage_cronjobs='on',
            can_update_permissions='on',
            can_create_cache_tables='on',
            can_create_depot_lists='on',
            can_cleanup_richtext='on',
        )
        self.assertNotIn(invitation.token_hash, mail.outbox[-1].body)

        recipient = Client()
        response = recipient.get(invitation_url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Mit bestehendem Konto anmelden')
        self.assertContains(response, 'name="username"')
        response = recipient.post(
            invitation_url,
            {
                'username': 'collaborator-account',
                'password1': 'Complex-passphrase-482!',
                'password2': 'Complex-passphrase-482!',
            },
        )

        self.assertRedirects(
            response,
            reverse('overview', args=[self.app.id]),
            fetch_redirect_response=False,
        )
        user = User.objects.get(username='collaborator-account')
        self.assertEqual(user.email, 'collaborator@example.com')
        access = AppAccess.objects.get(app=self.app, user=user)
        self.assertTrue(access.can_deploy)
        self.assertTrue(access.can_export)
        self.assertTrue(access.can_manage_domains)
        self.assertTrue(access.can_manage_cronjobs)
        self.assertTrue(access.can_update_permissions)
        self.assertTrue(access.can_create_cache_tables)
        self.assertTrue(access.can_create_depot_lists)
        self.assertTrue(access.can_cleanup_richtext)
        self.assertFalse(access.can_manage_settings)
        invitation.refresh_from_db()
        self.assertIsNotNone(invitation.accepted_at)
        self.assertEqual(invitation.accepted_by, user)
        self.assertEqual(recipient.get(invitation_url).status_code, 410)

    def test_invited_user_cannot_create_app_after_access_is_revoked(self):
        invitation, invitation_url = self.send_invitation('collaborator@example.com')
        recipient = Client()
        response = recipient.post(
            invitation_url,
            {
                'username': 'collaborator-account',
                'password1': 'Complex-passphrase-482!',
                'password2': 'Complex-passphrase-482!',
            },
        )
        self.assertEqual(response.status_code, 302)
        access = AppAccess.objects.get(user__username='collaborator-account')
        invitation.refresh_from_db()
        self.assertEqual(invitation.accepted_by, access.user)

        self.owner_client.post(
            reverse('app-access-remove', args=[self.app.id, access.id])
        )
        self.assertRedirects(
            recipient.get(reverse('create-app')),
            reverse('home'),
            fetch_redirect_response=False,
        )
        self.assertRedirects(
            recipient.post(reverse('create-app'), {}),
            reverse('home'),
            fetch_redirect_response=False,
        )
        response = recipient.get(reverse('home'))

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context['can_add_app'])

    def test_existing_user_must_sign_in_to_accept(self):
        user = User.objects.create_user(
            'collaborator', email='collaborator@example.com', password='test-password'
        )
        _, invitation_url = self.send_invitation('collaborator@example.com')

        recipient = Client()
        response = recipient.get(invitation_url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Mit bestehendem Konto anmelden')
        self.assertContains(response, reverse('two_factor:login'))

        recipient.force_login(user)
        self.assertEqual(recipient.get(invitation_url).status_code, 200)
        response = recipient.post(invitation_url, {'accept': 'yes'})
        self.assertRedirects(
            response,
            reverse('overview', args=[self.app.id]),
            fetch_redirect_response=False,
        )
        self.assertTrue(AppAccess.objects.filter(app=self.app, user=user).exists())

    def test_logged_in_user_with_different_email_can_confirm_acceptance(self):
        invitation, invitation_url = self.send_invitation('collaborator@example.com')
        recipient = Client()
        other_user = User.objects.create_user(
            'other', email='other@example.com', password='test-password'
        )
        recipient.force_login(other_user)

        response = recipient.get(invitation_url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response, 'Bestätige, dass du diese Einladung annehmen möchtest.'
        )
        response = recipient.post(invitation_url, {'accept': 'yes'})
        self.assertRedirects(
            response,
            reverse('overview', args=[self.app.id]),
            fetch_redirect_response=False,
        )
        self.assertTrue(
            AppAccess.objects.filter(app=self.app, user=other_user).exists()
        )
        invitation.refresh_from_db()
        self.assertEqual(invitation.accepted_by, other_user)

    def test_expired_invitation_cannot_be_accepted(self):
        invitation, invitation_url = self.send_invitation('collaborator@example.com')
        invitation.expires_at = timezone.now() - timedelta(seconds=1)
        invitation.save(update_fields=['expires_at'])

        self.assertEqual(Client().get(invitation_url).status_code, 410)

    def test_shared_user_permissions_are_independent_and_staging_creation_is_owner_only(
        self,
    ):
        collaborator = User.objects.create_user(
            'collaborator', email='collaborator@example.com', password='test-password'
        )
        access = AppAccess.objects.create(app=self.app, user=collaborator)
        client = Client()
        client.force_login(collaborator)

        self.assertRedirects(
            client.get(reverse('app-access', args=[self.app.id])),
            reverse('home'),
            fetch_redirect_response=False,
        )
        self.assertRedirects(
            client.post(reverse('app-start', args=[self.app.id])),
            reverse('home'),
            fetch_redirect_response=False,
        )
        self.assertRedirects(
            client.post(reverse('staging-create', args=[self.app.id])),
            reverse('home'),
            fetch_redirect_response=False,
        )

        AppEnv.objects.create(app=self.app)
        self.assertRedirects(
            client.get(f'/env/{self.app.id}/'),
            reverse('home'),
            fetch_redirect_response=False,
        )
        access.can_manage_settings = True
        access.save(update_fields=['can_manage_settings'])
        self.assertEqual(client.get(f'/env/{self.app.id}/').status_code, 200)

    def test_overview_keeps_read_only_tools_available_and_hides_restricted_actions(
        self,
    ):
        collaborator = User.objects.create_user(
            'collaborator', email='collaborator@example.com', password='test-password'
        )
        AppAccess.objects.create(app=self.app, user=collaborator)
        client = Client()
        client.force_login(collaborator)

        with patch.object(App, 'running', new=property(lambda app: True)):
            response = client.get(reverse('overview', args=[self.app.id]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'/mailtexts/{self.app.id}/')
        self.assertContains(response, f'/logs/{self.app.id}/')
        self.assertNotContains(response, reverse('app-start', args=[self.app.id]))
        self.assertNotContains(response, reverse('domain-manage', args=[self.app.id]))
        self.assertEqual(
            response.context['can_deploy'],
            response.context['permissions']['deploy'],
        )

    def test_granular_permissions_are_independent_from_settings_access(self):
        collaborator = User.objects.create_user(
            'collaborator', email='collaborator@example.com', password='test-password'
        )
        access = AppAccess.objects.create(
            app=self.app, user=collaborator, can_manage_settings=True
        )
        client = Client()
        client.force_login(collaborator)
        domain = Domain.objects.create(app=self.app, name='custom.example.org')
        actions = [
            (
                'manage_domains',
                'get',
                reverse('domain-manage', args=[self.app.id]),
                200,
            ),
            (
                'manage_domains',
                'post',
                reverse('domain-remove', args=[domain.id]),
                302,
            ),
            (
                'manage_cronjobs',
                'get',
                reverse('cronjob-manage', args=[self.app.id]),
                200,
            ),
            (
                'update_permissions',
                'get',
                reverse('update-permissions', args=[self.app.id]),
                200,
            ),
            (
                'create_cache_tables',
                'post',
                reverse('create-cache-table', args=[self.app.id]),
                302,
            ),
            ('create_depot_lists', 'post', f'/gdl/{self.app.id}/', 200),
            (
                'cleanup_richtext',
                'get',
                reverse('sanitize-richtext', args=[self.app.id]),
                200,
            ),
        ]

        def request_action(method, url):
            return getattr(client, method)(url)

        exec_result = MagicMock()
        exec_result.__getitem__.side_effect = lambda index: (0, b'')[index]
        exec_result.exit_code = 0
        exec_result.output = b''
        with (
            patch('adminconsole.forms.get_available_cronjobs', return_value=[]),
            patch('adminconsole.views.app.docker.from_env') as app_docker,
            patch('adminconsole.views.tools.docker.from_env') as tools_docker,
            patch('adminconsole.signals.subprocess.run'),
        ):
            app_docker.return_value.containers.get.return_value.exec_run.return_value = exec_result
            tools_docker.return_value.containers.get.return_value.exec_run.return_value = exec_result

            for _, method, url, _ in actions:
                response = request_action(method, url)
                self.assertRedirects(
                    response,
                    reverse('home'),
                    fetch_redirect_response=False,
                )

            for permission in dict.fromkeys(action[0] for action in actions):
                setattr(access, f'can_{permission}', True)
                access.save(update_fields=[f'can_{permission}'])
                for action_permission, method, url, status_code in actions:
                    if action_permission == permission:
                        response = request_action(method, url)
                        self.assertEqual(response.status_code, status_code)
                        if permission == 'manage_domains' and method == 'post':
                            self.assertFalse(
                                Domain.objects.filter(pk=domain.pk).exists()
                            )
                    elif url != reverse('domain-remove', args=[domain.id]):
                        self.assertRedirects(
                            request_action(method, url),
                            reverse('home'),
                            fetch_redirect_response=False,
                        )
                setattr(access, f'can_{permission}', False)
                access.save(update_fields=[f'can_{permission}'])

    def test_overview_only_shows_granted_granular_tools(self):
        collaborator = User.objects.create_user(
            'collaborator', email='collaborator@example.com', password='test-password'
        )
        AppAccess.objects.create(
            app=self.app, user=collaborator, can_create_cache_tables=True
        )
        client = Client()
        client.force_login(collaborator)

        with patch.object(App, 'running', new=property(lambda app: True)):
            response = client.get(reverse('overview', args=[self.app.id]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, reverse('create-cache-table', args=[self.app.id]))
        self.assertNotContains(response, reverse('domain-manage', args=[self.app.id]))
        self.assertNotContains(response, reverse('cronjob-manage', args=[self.app.id]))
        self.assertNotContains(
            response, reverse('update-permissions', args=[self.app.id])
        )
        self.assertNotContains(response, '/gdl/')
        self.assertNotContains(
            response, reverse('sanitize-richtext', args=[self.app.id])
        )

    def test_home_groups_accessible_staging_apps_but_not_inaccessible_ones(self):
        staging = App.objects.create(
            name='shared-app-staging',
            port=8011,
            git_clone_url='https://github.com/example/repo.git',
            git_branch='main',
            user=self.owner,
            staging_of=self.app,
        )
        collaborator = User.objects.create_user(
            'collaborator', email='collaborator@example.com', password='test-password'
        )
        AppAccess.objects.create(app=staging, user=collaborator)
        client = Client()
        client.force_login(collaborator)

        response = client.get(reverse('home'))
        self.assertRedirects(
            response,
            reverse('overview', args=[staging.id]),
            fetch_redirect_response=False,
        )

        AppAccess.objects.create(app=self.app, user=collaborator)
        other_app = App.objects.create(
            name='other-app',
            port=8012,
            git_clone_url='https://github.com/example/repo.git',
            git_branch='main',
            user=self.owner,
        )
        AppAccess.objects.create(app=other_app, user=collaborator)
        response = client.get(reverse('home'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'shared-app')
        self.assertContains(response, 'shared-app-staging')
        self.assertContains(response, 'other-app')
        self.assertNotContains(
            response, '<span class="badge bg-warning text-dark">Staging</span>'
        )
        grouped_apps = response.context['grouped_apps']
        self.assertEqual(grouped_apps['S'], [self.app])
        self.assertEqual(grouped_apps['O'], [other_app])

    def test_export_route_requires_export_permission(self):
        collaborator = User.objects.create_user(
            'collaborator', email='collaborator@example.com', password='test-password'
        )
        access = AppAccess.objects.create(app=self.app, user=collaborator)
        client = Client()
        client.force_login(collaborator)
        url = reverse('dumpdata', args=[self.app.id])

        self.assertRedirects(
            client.get(url), reverse('home'), fetch_redirect_response=False
        )
        access.can_export = True
        access.save(update_fields=['can_export'])
        self.assertEqual(client.get(url).status_code, 200)
