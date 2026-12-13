import logging
from functools import wraps

from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth import logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import redirect_to_login
from django.core.management import call_command
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import render, redirect

from adminconsole.forms import ProfileForm
from adminconsole.models import App, AppInvitation
from adminconsole.util import get_juntagrico_version_badge, pid_finished
from adminconsole.util.docker import get_container_statuses

audit_log = logging.getLogger('adminconsole.audit')


def user_can_add_app(user):
    if user.is_superuser:
        return True
    has_app = App.objects.filter(Q(user=user) | Q(accesses__user=user)).exists()
    was_invited = AppInvitation.objects.filter(accepted_by=user).exists()
    return not has_app and not was_invited


# wrong passwords in a row before the session is logged out
MAX_PASSWORD_FAILURES = 5


def client_address(request):
    # nginx passes the address of the client (proxy_params), gunicorn listens on a unix socket
    return request.META.get('HTTP_X_REAL_IP') or request.META.get('REMOTE_ADDR') or '-'


def confirm_post(page_title, button_text):
    """
    Runs the view only on POST, so the action is protected against CSRF.
    Any other request shows a page to confirm the action, which then submits a POST.
    """

    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            if request.method == 'POST':
                return view(request, *args, **kwargs)
            return render(
                request,
                'generic/submit.html',
                {
                    'page_title': page_title,
                    'button_text': button_text,
                },
            )

        return wrapper

    return decorator


def confirm_password(page_title, button_text):
    """
    Runs the view only on POST with the password of the user, e.g. before member data is exported,
    so a stolen session alone is not enough. After too many wrong passwords the session is logged out.
    """

    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            error = ''
            if request.method == 'POST':
                if request.user.check_password(request.POST.get('password', '')):
                    request.session.pop('password_failures', None)
                    return view(request, *args, **kwargs)
                failures = request.session.get('password_failures', 0) + 1
                request.session['password_failures'] = failures
                audit_log.warning(
                    'wrong password (%d) for %s by %s from %s',
                    failures,
                    request.path,
                    request.user,
                    client_address(request),
                )
                if failures >= MAX_PASSWORD_FAILURES:
                    logout(request)
                    return redirect_to_login(request.get_full_path())
                error = 'Das Passwort ist falsch.'
            return render(
                request,
                'generic/confirm_password.html',
                {
                    'page_title': page_title,
                    'button_text': button_text,
                    'error': error,
                },
            )

        return wrapper

    return decorator


@login_required
def home(request):
    superuser = request.user.is_superuser
    if superuser:
        available_apps = App.objects.filter(staging_of__isnull=True).order_by('name')
    else:
        available_apps = (
            App.objects.filter(
                Q(user=request.user) | Q(accesses__user=request.user),
                staging_of__isnull=True,
            )
            .distinct()
            .order_by('name')
        )
        # collect staging apps, where user can't access main app:
        available_apps |= (
            App.objects.filter(
                Q(user=request.user) | Q(accesses__user=request.user),
                staging_of__isnull=False,
            )
            .exclude(staging_of__in=available_apps)
            .distinct()
            .order_by('name')
        )
    number_of_apps = available_apps.count()
    if number_of_apps == 1 and not superuser:
        return redirect('overview', app_id=available_apps[0].id)

    # Group apps by their first letter
    from collections import defaultdict

    grouped_apps = defaultdict(list)
    for app in available_apps:
        first_letter = app.name[0].upper() if app.name else '#'
        grouped_apps[first_letter].append(app)

    return render(
        request,
        'generic/home.html',
        {
            'grouped_apps': dict(sorted(grouped_apps.items())),
            'number_of_apps': number_of_apps,
            'can_add_app': user_can_add_app(request.user),
        },
    )


@login_required
def profile(request):
    user = request.user
    if request.method == 'POST':
        form = ProfileForm(request.POST)
        if form.is_valid():
            user.email = form.cleaned_data.get('email')
            user.save()
            return redirect('/')
    else:
        form = ProfileForm({'email': user.email})
    return render(request, 'generic/profile.html', {'form': form})


@login_required
def pidcheck(request, pid):
    return JsonResponse({'finished': pid_finished(pid)})


@login_required
def health_status(request):
    """AJAX endpoint returning running and health status for all apps accessible to the user."""
    superuser = request.user.is_superuser
    if superuser:
        apps = App.objects.all()
    else:
        apps = App.objects.filter(
            Q(user=request.user) | Q(accesses__user=request.user)
        ).distinct()

    app_names = set(apps.values_list('name', flat=True))
    app_versions = dict(apps.values_list('name', 'version'))
    app_juntagrico_versions = dict(apps.values_list('name', 'juntagrico_version'))
    container_statuses = get_container_statuses(app_names, app_versions)

    # Build a flat dict: {app_name: {'running': bool, 'health': str|None, 'juntagrico_badge': str}}
    result = {}
    for name, status in container_statuses.items():
        juntagrico_ver = app_juntagrico_versions.get(name)
        result[name] = {
            'running': status['running'],
            'health': status.get('health'),
            'juntagrico_badge': get_juntagrico_version_badge(juntagrico_ver),
        }

    return JsonResponse(result)


@login_required
def app_health_status(request, app_id):
    """AJAX endpoint returning running and health status for a single app and its staging app (if any)."""
    try:
        app = App.objects.get(pk=app_id)
    except App.DoesNotExist:
        return JsonResponse({'error': 'not found'}, status=404)

    # Check access
    if not app.user_can(request.user):
        return JsonResponse({'error': 'forbidden'}, status=403)

    # Collect the app name and its staging app name (if exists)
    names = [app.name]
    app_versions = {app.name: app.version}
    staging = app.stagings.first()
    if staging and staging.user_can(request.user):
        names.append(staging.name)
        app_versions[staging.name] = staging.version

    container_statuses = get_container_statuses(set(names), app_versions)

    result = {}
    for name, status in container_statuses.items():
        result[name] = {
            'running': status['running'],
            'health': status.get('health'),
        }
    return JsonResponse(result)


@staff_member_required
def update_juntagrico_versions(request):
    """View to trigger fetching juntagrico versions from PyPI via POST."""
    if request.method == 'POST':
        call_command('update_juntagrico_versions')
        messages.success(request, 'Juntagrico versions have been updated from PyPI.')
    return redirect('admin:adminconsole_juntagricoversion_changelist')
