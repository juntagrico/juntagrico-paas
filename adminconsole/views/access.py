import hashlib
import secrets
from datetime import timedelta

from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.models import User
from django.contrib.auth.views import redirect_to_login
from django.core.mail import send_mail
from django.db import transaction
from django.http import HttpResponseForbidden, HttpResponseGone
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from adminconsole.decorators import owner_of_app
from adminconsole.forms import AppAccessForm, AppInviteForm, InvitationAcceptForm
from adminconsole.models import App, AppAccess, AppInvitation

INVITATION_EXPIRY = timedelta(days=7)


def _token_hash(token):
    return hashlib.sha256(token.encode('utf-8')).hexdigest()


def _access_context(app, invite_form=None):
    access_forms = [
        (access, AppAccessForm(instance=access))
        for access in app.accesses.select_related('user').order_by('user__email')
    ]
    invitations = app.invitations.filter(accepted_at__isnull=True).order_by('email')
    return {
        'app': app,
        'access_forms': access_forms,
        'invitations': invitations,
        'invite_form': invite_form or AppInviteForm(),
    }


@owner_of_app
def manage_access(request, app_id):
    app = get_object_or_404(App, pk=app_id)
    form = AppInviteForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        email = form.cleaned_data['email'].strip().casefold()
        if app.user and app.user.email.casefold() == email:
            form.add_error(
                'email', 'Die Inhaberin oder der Inhaber hat bereits Zugriff.'
            )
        else:
            token = secrets.token_urlsafe(32)
            AppInvitation.objects.update_or_create(
                app=app,
                email=email,
                defaults={
                    'invited_by': request.user,
                    'token_hash': _token_hash(token),
                    **{
                        field: form.cleaned_data[field]
                        for field in AppAccess.permission_field_names()
                    },
                    'expires_at': timezone.now() + INVITATION_EXPIRY,
                    'accepted_at': None,
                },
            )
            invitation_url = request.build_absolute_uri(
                reverse('app-invite-accept', args=[token])
            )
            try:
                sent = send_mail(
                    f'Einladung für {app.name}',
                    (
                        f'Du wurdest eingeladen, auf die App {app.name} zuzugreifen.\n\n'
                        f'Öffne innerhalb von 7 Tagen diesen Link, um den Zugriff anzunehmen:\n'
                        f'{invitation_url}\n'
                    ),
                    None,
                    [email],
                )
                if sent != 1:
                    raise OSError('Invitation email was not sent')
            except Exception:
                messages.error(
                    request, 'Die Einladungs-E-Mail konnte nicht gesendet werden.'
                )
            else:
                messages.success(request, f'Einladung an {email} wurde gesendet.')
            return redirect('app-access', app_id=app.id)

    return render(request, 'app/access.html', _access_context(app, form))


@require_POST
@owner_of_app
def update_access(request, app_id, access_id):
    app = get_object_or_404(App, pk=app_id)
    access = get_object_or_404(AppAccess, pk=access_id, app=app)
    form = AppAccessForm(request.POST, instance=access)
    if form.is_valid():
        form.save()
        messages.success(
            request, f'Berechtigungen für {access.user.email} aktualisiert.'
        )
    else:
        messages.error(request, 'Die Berechtigungen konnten nicht gespeichert werden.')
    return redirect('app-access', app_id=app.id)


@require_POST
@owner_of_app
def remove_access(request, app_id, access_id):
    app = get_object_or_404(App, pk=app_id)
    access = get_object_or_404(AppAccess, pk=access_id, app=app)
    email = access.user.email
    access.delete()
    messages.success(request, f'Zugriff für {email} wurde entfernt.')
    return redirect('app-access', app_id=app.id)


@require_POST
@owner_of_app
def cancel_invitation(request, app_id, invitation_id):
    app = get_object_or_404(App, pk=app_id)
    invitation = get_object_or_404(
        AppInvitation,
        pk=invitation_id,
        app=app,
        accepted_at__isnull=True,
    )
    invitation.delete()
    messages.success(request, 'Einladung wurde widerrufen.')
    return redirect('app-access', app_id=app.id)


def _accept(invitation_id, user, username=None, password=None):
    with transaction.atomic():
        invitation = AppInvitation.objects.select_for_update().get(pk=invitation_id)
        if invitation.accepted_at or invitation.expires_at <= timezone.now():
            return None, False

        email = invitation.email.casefold()
        if user is None:
            if User.objects.filter(email__iexact=email).exists():
                return None, True
            user = User(username=username, email=email)
            user.set_password(password)
            user.save()

        AppAccess.objects.update_or_create(
            app=invitation.app,
            user=user,
            defaults={
                field: getattr(invitation, field)
                for field in AppAccess.permission_field_names()
            },
        )
        invitation.accepted_at = timezone.now()
        invitation.accepted_by = user
        invitation.save(update_fields=['accepted_at', 'accepted_by'])
        return user, False


def accept_invitation(request, token):
    invitation = get_object_or_404(AppInvitation, token_hash=_token_hash(token))
    if invitation.accepted_at or invitation.expires_at <= timezone.now():
        return HttpResponseGone(
            'Diese Einladung ist abgelaufen oder wurde bereits verwendet.'
        )

    invited_users = User.objects.filter(email__iexact=invitation.email)
    if request.user.is_authenticated:
        user = request.user
        form = None
    else:
        user = None
        form = (
            None
            if invited_users.exists()
            else InvitationAcceptForm(request.POST or None, email=invitation.email)
        )

    if request.method == 'POST':
        if user is None:
            if form is None:
                return redirect_to_login(
                    request.get_full_path(), login_url=reverse('two_factor:login')
                )
            if form.is_valid():
                accepted_user, needs_login = _accept(
                    invitation.id,
                    None,
                    username=form.cleaned_data['username'],
                    password=form.cleaned_data['password1'],
                )
                if accepted_user is None and not needs_login:
                    return HttpResponseGone(
                        'Diese Einladung ist abgelaufen oder wurde bereits verwendet.'
                    )
            else:
                accepted_user = None
                needs_login = False
        elif request.POST.get('accept') == 'yes':
            accepted_user, needs_login = _accept(invitation.id, user)
            if accepted_user is None and not needs_login:
                return HttpResponseGone(
                    'Diese Einladung ist abgelaufen oder wurde bereits verwendet.'
                )
        else:
            return HttpResponseForbidden('Die Einladung muss bestätigt werden.')

        if needs_login:
            return redirect_to_login(
                request.get_full_path(), login_url=reverse('two_factor:login')
            )
        if accepted_user:
            if not request.user.is_authenticated:
                login(
                    request,
                    accepted_user,
                    backend='django.contrib.auth.backends.ModelBackend',
                )
            return redirect('overview', app_id=invitation.app_id)

    login_url = redirect_to_login(
        request.get_full_path(), login_url=reverse('two_factor:login')
    ).url
    return render(
        request,
        'generic/invitation_accept.html',
        {
            'app': invitation.app,
            'email': invitation.email,
            'form': form,
            'existing_user': user is not None,
            'email_registered': user is None and invited_users.exists(),
            'login_url': login_url,
            'token': token,
        },
    )
