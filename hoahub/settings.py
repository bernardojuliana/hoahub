"""
FILE: hoahub/settings.py
WHAT IT IS: Django project configuration file
WHAT IT DOES: Defines all settings for the HOA Hub project — database, apps,
              templates, static files, media files, authentication, and security.
WHY IT EXISTS: Django reads this file at startup to know how the project is configured.
"""

from pathlib import Path
from decouple import config  # reads values from the .env file

# --- SECTION: Base Directory ---
# Purpose: Build absolute paths inside the project using this base path.
BASE_DIR = Path(__file__).resolve().parent.parent


def _cast_debug(value):
    """Allow common deployment labels while still accepting normal booleans."""
    normalized = str(value).strip().lower()
    boolean_states = {
        '1': True,
        'yes': True,
        'true': True,
        'on': True,
        '0': False,
        'no': False,
        'false': False,
        'off': False,
    }
    if normalized in {'release', 'prod', 'production'}:
        return False
    if normalized in {'debug', 'dev', 'development'}:
        return True
    return boolean_states[normalized]


# --- SECTION: Security Settings ---
# Purpose: Core security configuration. SECRET_KEY must stay secret in production.

# IMPORTANT: SECRET_KEY is loaded from the .env file — never hardcode it here!
SECRET_KEY = config('SECRET_KEY')

# NOTE: Set DEBUG = False before deploying to production!
# When DEBUG is True, Django shows detailed error pages (useful for development only).
DEBUG = config('DEBUG', default=False, cast=_cast_debug)

# IMPORTANT: In production, list your domain here (e.g., ['yourdomain.com'])
ALLOWED_HOSTS = config('ALLOWED_HOSTS', default='localhost,127.0.0.1,hoahub.onrender.com,delnaciavillage.com, www.delnaciavillage.com').split(',')

# Trust the ngrok domain for CSRF so POST forms work over the tunnel
CSRF_TRUSTED_ORIGINS = [
    'https://hoahub.cgtechnprints.app',
    "https://delnaciavillage.com",
    "https://www.delnaciavillage.com",
    "https://hoahub.onrender.com",
]



# --- SECTION: Installed Applications ---
# Purpose: Register all Django built-in apps and our custom HOA Hub apps.
INSTALLED_APPS = [
    # Django's default apps
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    
    'cloudinary_storage',
    'cloudinary',

    # HOA Hub custom appsMEDIA_URL = '/media/'
    'accounts',    # User registration, login, roles (Admin, Homeowner, Tenant)
    'activity',    # Activity tracking
    'assets',      # Asset inventory and borrowing requests
    'payments',    # Dues, payment submissions, and verification
    'bookings',    # Amenity and event reservations
    'community',   # Announcements, complaints, and donations
    'dashboard',   # Role-based home views
]


# --- SECTION: Middleware ---
# Purpose: These run on every request/response cycle. Order matters.
MIDDLEWARE = [
    'hoahub.hcheck.SystemIntegrityMiddleware',

    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',

    'django.contrib.sessions.middleware.SessionMiddleware',

    'django.middleware.common.CommonMiddleware',

    'django.middleware.csrf.CsrfViewMiddleware',

    'django.contrib.auth.middleware.AuthenticationMiddleware',

    'django.contrib.messages.middleware.MessageMiddleware',

    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]
ROOT_URLCONF = 'hoahub.urls'


# --- SECTION: Templates ---
# Purpose: Tell Django where to find HTML template files.
TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        # Look for templates in the top-level /templates/ folder
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,  # Also look inside each app's templates/ folder
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'community.context_processors.notifications',
            ],
        },
    },
]

WSGI_APPLICATION = 'hoahub.wsgi.application'

# PayMongo Test Mode Configuration
PAYMONGO_SECRET_KEY = config('PAYMONGO_SECRET_KEY', default='')
PAYMONGO_PUBLIC_KEY = config('PAYMONGO_PUBLIC_KEY', default='')
PAYMONGO_WEBHOOK_SECRET = config('PAYMONGO_WEBHOOK_SECRET', default='')

import os
RESEND_API_KEY = os.getenv("RESEND_API_KEY")

SEMAPHORE_API_KEY = config('SEMAPHORE_API_KEY', default='')
SEMAPHORE_SENDERNAME = config(
    'SEMAPHORE_SENDERNAME',
    default='DNV4'
)

IPROG_SMS_API_TOKEN = config(
    'IPROG_SMS_API_TOKEN',
    default=''
)

REQUIRE_LOGIN_OTP = config(
    'REQUIRE_LOGIN_OTP',
    default=True,
    cast=bool
)

# --- SECTION: Database ---
# Purpose: Connect Django to MySQL using credentials stored in .env file.
# NOTE: We use mysqlclient as the database adapter (installed in requirements.txt)
DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.mysql',
        'NAME': config('DB_NAME'),
        'USER': config('DB_USER'),
        'PASSWORD': config('DB_PASSWORD'),
        'HOST': config('DB_HOST', default='localhost'),
        'PORT': config('DB_PORT', default='3306'),

        # Keep the database connection alive between requests
        'CONN_MAX_AGE': 600,
        'CONN_HEALTH_CHECKS': True,
        

        'OPTIONS': {
            'charset': 'utf8mb4',
        },
    }
}

# --- SECTION: Custom User Model ---
# Purpose: Tell Django to use our custom User model from the accounts app
#          instead of the default Django User model.
# NOTE: This must be set BEFORE running the first migration!
AUTH_USER_MODEL = 'accounts.CustomUser'


# --- SECTION: Password Validation ---
# Purpose: Enforce strong password rules for all users.
# NOTE: Django hashes passwords automatically — plain text passwords are never stored.
AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
        'OPTIONS': {'min_length': 8},  # Minimum 8 characters
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]


# --- SECTION: Login / Logout URLs ---
# Purpose: Where Django redirects users after login/logout actions.
LOGIN_URL = '/accounts/login/'
LOGIN_REDIRECT_URL = '/dashboard/home/'
LOGOUT_REDIRECT_URL = '/accounts/login/'


# --- SECTION: Internationalization ---
# Purpose: Language and timezone settings for the project.
LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'Asia/Manila'  # Philippine Standard Time (GMT+8)
USE_I18N = True
USE_TZ = True


# --- SECTION: Static Files ---
# Purpose: Configure where CSS, JS, and image files are stored and served from.
STATIC_URL = '/static/'
STATICFILES_DIRS = [
    BASE_DIR / 'static',  # Our project-level static folder
]
# STATIC_ROOT is where collectstatic copies files for production deployment

STATIC_ROOT = BASE_DIR / 'staticfiles'



# --- SECTION: Media Files ---
# Purpose: Configure where uploaded files (payment proofs, photos, docs) are stored.
# IMPORTANT: Media files are user-uploaded — never mix with static files!
MEDIA_URL = '/media/'
CLOUDINARY_STORAGE = {
    'CLOUD_NAME': config('CLOUDINARY_CLOUD_NAME'),
    'API_KEY': config('CLOUDINARY_API_KEY'),
    'API_SECRET': config('CLOUDINARY_API_SECRET'),
}
STORAGES = {
    'default': {
        'BACKEND': 'cloudinary_storage.storage.MediaCloudinaryStorage',
    },
    'staticfiles': {
        'BACKEND': 'whitenoise.storage.CompressedManifestStaticFilesStorage',
    },
}


# --- SECTION: Default Primary Key ---
# Purpose: Use BigAutoField as the default primary key type for all models.
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'


# --- SECTION: Email Settings ---
# Purpose: Configure Django to send emails via Gmail SMTP for forgot-password resets.
# IMPORTANT: Fill in EMAIL_HOST_USER and EMAIL_HOST_PASSWORD in your .env file.
#            Use a Gmail App Password — NOT your regular Gmail password.
EMAIL_BACKEND   = 'django.core.mail.backends.smtp.EmailBackend'
EMAIL_HOST      = 'smtp.gmail.com'
EMAIL_PORT      = 587
EMAIL_USE_TLS   = True   # TLS encrypts the connection to Gmail's SMTP server
EMAIL_HOST_USER     = config('EMAIL_HOST_USER',     default='')
EMAIL_HOST_PASSWORD = config('EMAIL_HOST_PASSWORD', default='')
DEFAULT_FROM_EMAIL  = config('DEFAULT_FROM_EMAIL',  default='HOA Hub <noreply@hoahub.com>')

# NOTE: In development you can swap the backend above to this line to print
#       emails to the terminal console instead of actually sending them:
#       EMAIL_BACKEND = 'django.core.mail.backends.console.EmailBackend'


# --- SECTION: Django Messages Framework ---
# Purpose: Flash messages shown to users after actions (success, error, warning).
from django.contrib.messages import constants as messages

MESSAGE_TAGS = {
    messages.DEBUG:   'secondary',
    messages.INFO:    'info',
    messages.SUCCESS: 'success',
    messages.WARNING: 'warning',
    messages.ERROR:   'danger',  # Bootstrap uses 'danger' instead of 'error'
}
