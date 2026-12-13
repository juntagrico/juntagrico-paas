from functools import wraps

from django.contrib.auth.views import redirect_to_login
from django.shortcuts import get_object_or_404, redirect

from adminconsole.models import App, Domain


def app_access(permission=None, owner_only=False):
    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            if request.user.is_authenticated:
                app = get_object_or_404(App, id=kwargs['app_id'])
                if owner_only:
                    allowed = app.is_owner(request.user)
                else:
                    allowed = app.user_can(request.user, permission)
                if allowed:
                    return view(request, *args, **kwargs)
                return redirect('home')
            else:
                return redirect_to_login(request.get_full_path())

        return wrapper

    return decorator


def owner_of_app(view):
    return app_access(owner_only=True)(view)


def domain_access(permission=None, owner_only=False):
    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            if request.user.is_authenticated:
                domain = get_object_or_404(Domain, id=kwargs['domain_id'])
                if owner_only:
                    allowed = domain.app.is_owner(request.user)
                else:
                    allowed = domain.app.user_can(request.user, permission)
                if allowed:
                    return view(request, *args, **kwargs)
                return redirect('home')
            return redirect_to_login(request.get_full_path())

        return wrapper

    return decorator


def owner_of_domain(view):
    return domain_access(owner_only=True)(view)
