"""
FILE: accounts/views.py
WHAT IT IS: View functions for the accounts app
WHAT IT DOES: Handles user registration, login, logout, profile, and admin approvals
WHY IT EXISTS: Each URL the user visits needs a view function to process the request
               and return the right HTML page or redirect.

Views defined here:
  - register_view          → new user sign-up page
  - login_view             → login page with role-based redirect
  - logout_view            → logs out and redirects to login
  - profile_view           → view and edit your own profile
  - pending_approvals_view → admin only: list of users waiting for approval
  - approve_user_view      → admin only: approve a pending user
  - reject_user_view       → admin only: reject/delete a pending user
  - suspend_user_view      → admin only: suspend an active approved user
  - unsuspend_user_view    → admin only: reactivate a suspended user
  - user_detail_view       → admin only: view full profile of any user
"""
import requests
import math
import time
import hashlib
import secrets
import logging
from django.conf import settings
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth import authenticate, login, logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.core.mail import send_mail

from django.utils import timezone
from django.utils.dateparse import parse_datetime
from datetime import date, timedelta
from django.db import transaction
from django.core.cache import cache
from django.core.paginator import Paginator
from django.core import signing
from django.template.loader import render_to_string
from django.urls import reverse

from .models import CustomUser, UserRole, PendingRegistration, Property, PropertyTransferRecord
from decimal import Decimal, InvalidOperation
from .forms import (
    RegistrationForm,
    ProfileEditForm,
    StrongPasswordChangeForm,
    StrongSetPasswordForm,
    clean_lot_area,
    username_is_taken,
)
from django.core.exceptions import ValidationError as DjangoValidationError
from community.services import notify_admins, notify_user
from payments.services import (
    reconcile_monthly_dues_for_property,
    generate_monthly_dues,
    generate_future_monthly_dues_for_member,
    generate_tenant_monthly_dues,
    generate_future_tenant_monthly_dues,
)

logger = logging.getLogger(__name__)

# --- SECTION: Helper — Admin Access Check ---
# Purpose: A reusable check to block non-admins from admin-only pages.
# If the user is not an admin, redirect them to their dashboard with an error.

def admin_required(view_func):
    """
    Decorator that checks if the logged-in user has the ADMIN role.
    If not, they are redirected to the dashboard with an error message.

    Usage: Place @admin_required above any view that only admins should access.
    """
    def wrapper(request, *args, **kwargs):
        # First make sure they are logged in
        if not request.user.is_authenticated:
            return redirect('accounts:login')

        # Then check if they are an admin
        # IMPORTANT: This prevents homeowners/tenants from accessing admin pages
        if request.user.role != UserRole.ADMIN:
            messages.error(request, "You do not have permission to access that page.")
            return redirect('dashboard:home')

        return view_func(request, *args, **kwargs)

    # Preserve the original function name (needed for Django's URL resolver)
    wrapper.__name__ = view_func.__name__
    return wrapper



def _extra_property_form_values(request):
    blocks = request.POST.getlist('extra_property_block')
    lots = request.POST.getlist('extra_property_lot')
    streets = request.POST.getlist('extra_property_street')
    lot_sizes = request.POST.getlist('extra_property_lot_size_sqm')
    count = max(len(blocks), len(lots), len(streets), len(lot_sizes))
    return [
        {
            'block': blocks[i] if i < len(blocks) else '',
            'lot': lots[i] if i < len(lots) else '',
            'street': streets[i] if i < len(streets) else '',
            'lot_size_sqm': lot_sizes[i] if i < len(lot_sizes) else '',
        }
        for i in range(count)
    ]


def _collect_registration_properties(request, cleaned):
    """
    Return validated property dictionaries for homeowner registration.
    The first property uses RegistrationForm fields; additional properties
    are posted as repeated extra_property_* fields.
    """
    if cleaned.get('role') != UserRole.HOMEOWNER:
        return []

    blocks = request.POST.getlist('extra_property_block')
    lots = request.POST.getlist('extra_property_lot')
    streets = request.POST.getlist('extra_property_street')
    lot_sizes = request.POST.getlist('extra_property_lot_size_sqm')

    # All repeated lists must have the same length.
    if not (len(blocks) == len(lots) == len(streets) == len(lot_sizes)):
        raise ValueError("Please check the additional property fields and try again.")

    properties = [{
        'block': str(cleaned['block']).strip(),
        'lot': str(cleaned['lot']).strip(),
        'street': str(cleaned['street']).strip(),
        'lot_size_sqm': str(cleaned['lot_size_sqm']),
    }]

    for index, values in enumerate(zip(blocks, lots, streets, lot_sizes), start=2):
        block, lot, street, lot_size_raw = values
        block, lot, street = block.strip(), lot.strip(), street.strip()
        if not any((block, lot, street, lot_size_raw)):
            continue
        if not all((block, lot, street, lot_size_raw)):
            raise ValueError(f"Please complete all required fields for Property {index}.")
        allowed_streets = {
            value for value, _label in RegistrationForm.STREET_CHOICES if value
        }
        if street not in allowed_streets:
            raise ValueError(f"Please select a valid street for Property {index}.")

        try:
            lot_size = clean_lot_area(lot_size_raw, required=True)
        except DjangoValidationError as exc:
            raise ValueError(f"Property {index}: {exc.messages[0]}")

        properties.append({
            'block': block,
            'lot': lot,
            'street': street,
            'lot_size_sqm': str(lot_size),
        })

    # Prevent duplicates within this registration and across existing records.
    seen = set()
    for index, item in enumerate(properties, start=1):
        key = (
            item['block'].strip().casefold(),
            item['lot'].strip().casefold(),
            item['street'].strip().casefold(),
        )
        if key in seen:
            raise ValueError(
                f"Property {index} duplicates another property in this registration."
            )
        seen.add(key)

        if (
            CustomUser.objects.filter(
                role=UserRole.HOMEOWNER,
                block__iexact=item['block'],
                lot__iexact=item['lot'],
                street__iexact=item['street'],
                is_deleted=False,
            ).exists()
            or PendingRegistration.objects.filter(
                role=UserRole.HOMEOWNER,
                block__iexact=item['block'],
                lot__iexact=item['lot'],
                street__iexact=item['street'],
            ).exists()
            or Property.objects.filter(
                block__iexact=item['block'],
                lot__iexact=item['lot'],
                street__iexact=item['street'],
                is_active=True,
            ).exists()
        ):
            raise ValueError(
                f"Property {index} (Block {item['block']}, Lot {item['lot']}) "
                "already exists or is pending registration."
            )

    return properties


# --- SECTION: Registration View ---
# Purpose: Show the sign-up form and create a new (unapproved) user account.

def register_view(request):
    """
    Handles new user registration.

    The user is NOT created in CustomUser yet.

    Flow:
    Register
        ↓
    Save temporary registration
        ↓
    Send verification email
        ↓
    User clicks link within 24 hours
        ↓
    Create CustomUser
        ↓
    Wait for admin approval
    """

    if request.user.is_authenticated:
        return redirect('dashboard:home')

    if request.method == 'POST':
        form = RegistrationForm(request.POST, request.FILES)

        if form.is_valid():
            # Get the validated registration data
            cleaned = form.cleaned_data

            # Collect every property before creating the temporary registration.
            # Tenants keep the existing single-address registration behavior.
            try:
                submitted_properties = _collect_registration_properties(request, cleaned)
            except ValueError as exc:
                form.add_error(None, str(exc))
                return render(
                    request,
                    'accounts/register.html',
                    {
                        'form': form,
                        'extra_properties': _extra_property_form_values(request),
                    }
                )

            # Remove any old/expired pending registration
            # for the same username or email.
            PendingRegistration.objects.filter(
                username__iexact=cleaned['username']
            ).delete()

            PendingRegistration.objects.filter(
                email__iexact=cleaned['email']
            ).delete()

            # Get the hashed password without saving CustomUser.
            temp_user = form.save(commit=False)
            temp_user.set_password(cleaned['password1'])

            # Create temporary registration.
            pending = PendingRegistration(
                username=cleaned['username'],
                first_name=cleaned['first_name'],
                last_name=cleaned['last_name'],
                email=cleaned['email'],
                role=cleaned['role'],
                block=cleaned['block'],
                lot=cleaned['lot'],
                street=cleaned['street'],
                lot_size_sqm=cleaned.get('lot_size_sqm') or 0,
                property_data=submitted_properties,
                address=cleaned.get('address', ''),
                contact_number=cleaned['contact_number'],
                linked_homeowner=cleaned.get('linked_homeowner'),
                landlord_name=cleaned.get('landlord_name', ''),
                landlord_contact_number=cleaned.get(
                    'landlord_contact_number', ''
                ),
                landlord_address=cleaned.get('landlord_address', ''),
                password=temp_user.password,
                document=cleaned.get('document'),
                terms_accepted=cleaned['terms_accepted'],
                expires_at=timezone.now() + timedelta(hours=24),
            )

            pending.save()

            # Use the temporary registration token.
            token = str(pending.verification_token)

            verification_url = request.build_absolute_uri(
                reverse(
                    'accounts:verify_email',
                    kwargs={'token': token}
                )
            )

            email_body = render_to_string(
                'accounts/email_verification.txt',
                {
                    'user': pending,
                    'verification_url': verification_url,
                }
            )

            try:
                response = requests.post(
                    'https://api.resend.com/emails',
                    headers={
                        'Authorization': (
                            f'Bearer {settings.RESEND_API_KEY}'
                        ),
                        'Content-Type': 'application/json',
                    },
                    json={
                        'from': (
                            'DNV4 HOA <no-reply@delnaciavillage.com>'
                        ),
                        'to': [pending.email],
                        'subject': (
                            'DNV4 HOA — Verify your email address'
                        ),
                        'text': email_body,
                    },
                    timeout=15,
                )

                response.raise_for_status()

            except requests.RequestException:
                # If email sending fails, remove the temporary
                # registration so nothing remains.
                if pending.document:
                    pending.document.delete(save=False)

                pending.delete()

                form.add_error(
                    None,
                    "We could not send the verification email. "
                    "Please try again."
                )

                return render(
                    request,
                    'accounts/register.html',
                    {
                        'form': form,
                        'extra_properties': _extra_property_form_values(request),
                    }
                )

            return render(
                request,
                'accounts/email_verification_sent.html',
                {
                    'email': pending.email,
                }
            )

    else:
        form = RegistrationForm()

    return render(
        request,
        'accounts/register.html',
        {
            'form': form,
            'extra_properties': _extra_property_form_values(request) if request.method == 'POST' else [],
        }
    )
    
@login_required
def delete_account(request):
    if request.method == "POST":
        user = request.user

        user.is_deleted = True
        user.deleted_at = timezone.now()
        user.is_active = False
        user.save(
            update_fields=[
                "is_deleted",
                "deleted_at",
                "is_active",
            ]
        )
        notify_admins(
            "Account deleted",
            f"{user.get_full_name() or user.username} has deleted their HOA account.",
            reverse("accounts:pending_approvals") + "?tab=all&status=deleted",

        )

        logout(request)

        messages.success(
            request,
            "Your account has been deleted. "
            "Your bookings and transaction history have been retained."
        )

        return redirect("accounts:login")

    return redirect("accounts:profile")


# --- SECTION: Email Verification View ---
# Purpose: Create the user's account only after email verification.

def verify_email_view(request, token):
    pending = get_object_or_404(
        PendingRegistration,
        verification_token=token
    )

    # Check if the 24-hour verification period has expired.
    if pending.is_expired():
        if pending.document:
            pending.document.delete(save=False)

        pending.delete()

        messages.error(
            request,
            "That verification link has expired. "
            "Please register again."
        )

        return redirect('accounts:register')

    # Prevent duplicate accounts if another account was created
    # with the same username or email while this registration was pending.
    if username_is_taken(pending.username):
        messages.error(
            request,
            "This username is already registered. "
            "Please use a different username."
        )

        return redirect('accounts:register')

    if CustomUser.objects.filter(
        email__iexact=pending.email,
        is_deleted=False,
    ).exists():
        messages.error(
            request,
            "This email address is already registered."
        )

        return redirect('accounts:register')

    # Keep the document path before deleting the pending record.
    document_name = (
        pending.document.name
        if pending.document
        else None
    )

    # Create the REAL CustomUser only now.
    with transaction.atomic():

        user = CustomUser(
            username=pending.username,
            first_name=pending.first_name,
            last_name=pending.last_name,
            email=pending.email,
            role=pending.role,
            block=pending.block,
            lot=pending.lot,
            street=pending.street,
            lot_size_sqm=pending.lot_size_sqm,
            address=pending.address,
            contact_number=pending.contact_number,
            linked_homeowner=pending.linked_homeowner,
            landlord_name=pending.landlord_name,
            landlord_contact_number=pending.landlord_contact_number,
            landlord_address=pending.landlord_address,
            terms_accepted=pending.terms_accepted,

            # Email is now verified.
            email_verified=True,

            # Still waiting for admin approval.
            is_approved=False,
            is_active=False,
        )

        # Password was already hashed during registration.
        user.password = pending.password

        # Keep the uploaded document.
        if document_name:
            user.document.name = document_name

        user.save()

        # Create each submitted property as pending admin review.
        # Keep the first address in CustomUser fields for legacy features.
        property_items = pending.property_data or []
        if user.role == UserRole.HOMEOWNER and not property_items:
            # Backward compatibility for registrations created before this feature.
            property_items = [{
                'block': pending.block,
                'lot': pending.lot,
                'street': pending.street,
                'lot_size_sqm': str(pending.lot_size_sqm),
            }]

        if user.role == UserRole.HOMEOWNER:
            Property.objects.bulk_create([
                Property(
                    homeowner=user,
                    block=item['block'],
                    lot=item['lot'],
                    street=item.get('street', ''),
                    lot_size_sqm=Decimal(str(item['lot_size_sqm'])),
                    address=f"Block {item['block']}, Lot {item['lot']}, {item.get('street', '')}",
                    is_active=False,  # requires admin approval
                )
                for item in property_items
            ])

        # Delete the temporary registration.
        # The document itself is NOT deleted because the
        # CustomUser now uses the same stored file.
        pending.delete()

    # Notify admins that this user is now ready for approval.
    notify_admins(
        "New registration pending approval",
        (
            f"{user.get_full_name() or user.username} "
            "has verified their email and is waiting for approval."
        ),
        reverse('accounts:pending_approvals'),
    )

    messages.success(
        request,
        "Email verified! Your registration is now pending "
        "admin approval. You will be notified once it is activated."
    )

    return redirect('accounts:login')

# --- SECTION: SMS OTP Helpers ---

def normalize_phone_number(phone):
    """
    Converts common Philippine phone formats to 09xxxxxxxxx format
    if possible. Semaphore accepts Philippine mobile numbers.
    """
    phone = (phone or '').strip().replace(' ', '').replace('-', '')

    if phone.startswith('+63'):
        phone = '0' + phone[3:]
    elif phone.startswith('63'):
        phone = '0' + phone[2:]

    return phone


def send_login_otp(request, user):
    """
    Send login OTP through IPROG and save the OTP hash in the session.
    """

    print("========== LOGIN OTP START ==========")

    phone = normalize_phone_number(user.contact_number)

    print("Original phone:", user.contact_number)
    print("Normalized phone:", phone)

    if not phone:
        print("OTP ERROR: No phone number")
        return False, "No mobile number is registered on your account."

    if not settings.IPROG_SMS_API_TOKEN:
        print("OTP ERROR: IPROG token is missing")
        return False, "IPROG SMS API token is not configured."

    # Convert 09XXXXXXXXX → 63XXXXXXXXXX
    if phone.startswith('0'):
        phone = '63' + phone[1:]

    print("IPROG phone:", phone)
    print("Calling IPROG API...")

    try:
        response = requests.post(
            'https://iprogsms.com/api/v1/otp/send_otp',
            headers={
                'Content-Type': 'application/json',
            },
            json={
                'api_token': settings.IPROG_SMS_API_TOKEN,
                'phone_number': phone,
                'message': (
                    'DNV4 HOA login verification code is :otp. '
                    'This code expires in 5 minutes. '
                    'Do not share this code.'
                ),
                'code_length': 6,
            },
            timeout=10,
        )

        print("IPROG API RESPONDED")
        print("HTTP STATUS:", response.status_code)
        print("RAW RESPONSE:", response.text)

        response.raise_for_status()

        try:
            data = response.json()
        except ValueError:
            print("OTP ERROR: IPROG returned non-JSON")
            return False, "Invalid response received from IPROG SMS."

        print("IPROG JSON:", data)

        if data.get('status') != 'success':
            error_message = data.get(
                'message',
                'IPROG failed to send the OTP.'
            )

            print("OTP ERROR:", error_message)

            return False, str(error_message)

        otp_code = str(
            data.get('data', {}).get('otp_code', '')
        ).strip()

        print("OTP returned:", bool(otp_code))

        if not otp_code:
            return False, "IPROG did not return an OTP code."

        # Store only hashed OTP
        otp_hash = hashlib.sha256(
            otp_code.encode('utf-8')
        ).hexdigest()

        request.session['login_otp_user_id'] = user.pk
        request.session['login_otp_hash'] = otp_hash
        request.session['login_otp_expires'] = time.time() + 300
        request.session['login_otp_sent_at'] = time.time()
        request.session['login_sms_otp_sent_at'] = time.time()
        request.session['login_otp_channel'] = 'sms'

        request.session.modified = True

        print("OTP SESSION SAVED")
        print("========== LOGIN OTP SUCCESS ==========")

        return True, None

    except requests.Timeout:
        print("OTP ERROR: IPROG REQUEST TIMED OUT")

        return False, (
            "The OTP service took too long to respond. "
            "Please try again."
        )

    except requests.RequestException as e:
        print("OTP REQUEST ERROR:", str(e))

        if getattr(e, 'response', None) is not None:
            try:
                error_data = e.response.json()
                print("IPROG ERROR RESPONSE:", error_data)

                return False, (
                    f"IPROG SMS error: "
                    f"{error_data.get('message', error_data)}"
                )

            except ValueError:
                print("IPROG ERROR TEXT:", e.response.text)

                return False, (
                    f"IPROG SMS error: {e.response.text}"
                )

        return False, f"Unable to send OTP: {str(e)}"

    except Exception as e:
        print("UNEXPECTED OTP ERROR:", repr(e))

        return False, "An unexpected error occurred while sending OTP."
            
def mask_email(email):
    """Mask an email address before showing it on the OTP page."""
    email = (email or "").strip()
    if "@" not in email:
        return ""
    local, domain = email.split("@", 1)
    if not local:
        return f"***@{domain}"
    visible = local[0]
    return f"{visible}{'*' * min(max(len(local) - 1, 3), 8)}@{domain}"


def send_login_email_otp(request, user):
    """
    Send a separate 6-digit login OTP to the user's registered email.
    Only the OTP hash is stored in the session.
    """
    if not user.email:
        return False, "No email address is registered on your account."

    otp_code = f"{secrets.randbelow(1_000_000):06d}"
    subject = "DNV4 HOA — Login verification code"
    message = (
        f"Hello {user.get_full_name() or user.username},\n\n"
        f"Your DNV4 HOA login verification code is: {otp_code}\n\n"
        "This code expires in 5 minutes. Do not share this code with anyone.\n\n"
        "If you did not try to log in, you can ignore this email."
    )

    try:
        sent_count = send_mail(
            subject=subject,
            message=message,
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[user.email],
            fail_silently=False,
        )
        if sent_count != 1:
            logger.error("Email OTP was not accepted by the configured email backend.")
            return False, "We could not send the email OTP. Please try again."

        request.session["login_otp_user_id"] = user.pk
        request.session["login_otp_hash"] = hashlib.sha256(
            otp_code.encode("utf-8")
        ).hexdigest()
        request.session["login_otp_expires"] = time.time() + 300
        request.session["login_otp_sent_at"] = time.time()
        request.session["login_otp_channel"] = "email"
        request.session.modified = True
        return True, None

    except Exception:
        logger.exception("Failed to send login OTP email.")
        return False, "We could not send the email OTP. Please try again."


def send_email_otp_view(request):
    """Send or resend the login OTP to the registered email address."""
    if request.user.is_authenticated:
        return redirect("dashboard:home")

    if request.method != "POST":
        return redirect("accounts:verify_otp")

    user_id = request.session.get("login_otp_user_id")
    if not user_id:
        messages.error(request, "Your OTP session has expired. Please log in again.")
        return redirect("accounts:login")

    user = get_object_or_404(
        CustomUser,
        pk=user_id,
        is_approved=True,
        is_active=True,
        is_deleted=False,
    )

    last_sent = request.session.get("login_email_otp_sent_at")
    if last_sent:
        elapsed = time.time() - float(last_sent)
        if elapsed < 60:
            remaining = int(60 - elapsed)
            messages.warning(
                request,
                f"Please wait {remaining} second(s) before requesting another email OTP.",
            )
            return redirect("accounts:verify_otp")

    otp_sent, otp_error = send_login_email_otp(request, user)
    if not otp_sent:
        messages.error(request, otp_error or "Unable to send email OTP.")
        return redirect("accounts:verify_otp")

    request.session["login_email_otp_sent_at"] = time.time()
    request.session.modified = True
    messages.success(
        request,
        f"An OTP has been sent to your registered email ({mask_email(user.email)}).",
    )
    return redirect("accounts:verify_otp")


def mask_phone(phone):
    """
    Example:
    09171234567 → 0917******567
    """

    phone = normalize_phone_number(phone)

    if len(phone) <= 7:
        return phone

    return phone[:4] + '*' * (len(phone) - 7) + phone[-3:]

# --- SECTION: OTP Verification View ---

def verify_otp_view(request):
    """Verify the currently active email or SMS OTP before completing login."""
    if request.user.is_authenticated:
        return redirect("dashboard:home")

    user_id = request.session.get("login_otp_user_id")
    otp_hash = request.session.get("login_otp_hash")
    otp_expires = request.session.get("login_otp_expires")

    if not user_id or not otp_hash or not otp_expires:
        messages.error(request, "Your OTP session has expired. Please log in again.")
        return redirect("accounts:login")

    if time.time() > float(otp_expires):
        for key in (
            "login_otp_user_id", "login_otp_hash", "login_otp_expires",
            "login_otp_sent_at", "login_otp_channel", "login_sms_otp_sent_at",
            "login_email_otp_sent_at", "login_remember_me",
        ):
            request.session.pop(key, None)
        messages.error(request, "Your OTP has expired. Please log in again.")
        return redirect("accounts:login")

    user = get_object_or_404(
        CustomUser,
        pk=user_id,
        is_approved=True,
        is_active=True,
        is_deleted=False,
    )

    if request.method == "POST":
        entered_otp = request.POST.get("otp", "").strip()
        entered_hash = hashlib.sha256(entered_otp.encode("utf-8")).hexdigest()

        if not entered_otp.isdigit() or len(entered_otp) != 6 or entered_hash != otp_hash:
            messages.error(request, "Invalid OTP. Please try again.")
            return render(
                request,
                "accounts/otp_verification.html",
                {
                    "masked_phone": mask_phone(user.contact_number),
                    "masked_email": mask_email(user.email),
                    "otp_channel": request.session.get("login_otp_channel", "email"),
                },
            )

        remember_me = request.session.get("login_remember_me", False)

        for key in (
            "login_otp_user_id", "login_otp_hash", "login_otp_expires",
            "login_otp_sent_at", "login_otp_channel", "login_sms_otp_sent_at",
            "login_email_otp_sent_at", "login_remember_me",
        ):
            request.session.pop(key, None)

        login(request, user)
        request.session.set_expiry(2592000 if remember_me else 0)

        messages.success(
            request,
            f"Welcome back, {user.get_full_name() or user.username}!",
        )
        return redirect("dashboard:home")

    return render(
        request,
        "accounts/otp_verification.html",
        {
            "masked_phone": mask_phone(user.contact_number),
            "masked_email": mask_email(user.email),
            "otp_channel": request.session.get("login_otp_channel", "email"),
        },
    )


# --- SECTION: Resend OTP ---

def resend_otp_view(request):
    """Send a new OTP to the registered mobile number when SMS is selected."""
    if request.user.is_authenticated:
        return redirect("dashboard:home")

    if request.method != "POST":
        return redirect("accounts:verify_otp")

    user_id = request.session.get("login_otp_user_id")
    if not user_id:
        messages.error(request, "Your OTP session has expired. Please log in again.")
        return redirect("accounts:login")

    last_sent = request.session.get("login_sms_otp_sent_at")
    if last_sent:
        elapsed = time.time() - float(last_sent)
        if elapsed < 60:
            remaining = int(60 - elapsed)
            messages.warning(
                request,
                f"Please wait {remaining} second(s) before requesting another SMS OTP.",
            )
            return redirect("accounts:verify_otp")

    user = get_object_or_404(
        CustomUser,
        pk=user_id,
        is_approved=True,
        is_active=True,
        is_deleted=False,
    )

    otp_sent, otp_error = send_login_otp(request, user)
    if not otp_sent:
        messages.error(request, otp_error or "Unable to send SMS OTP.")
        return redirect("accounts:verify_otp")

    messages.success(
        request,
        f"A new OTP has been sent to your registered mobile number ({mask_phone(user.contact_number)}).",
    )
    return redirect("accounts:verify_otp")


# --- SECTION: Login View ---
# Purpose: Authenticate credentials first, then require SMS OTP
# before creating the Django authenticated session.

def login_view(request):
    """
    Handles login with optional SMS OTP.

    Flow:
        Username + Password
        → Account checks
        → SMS OTP
        → OTP verification
        → Dashboard
    """

    if request.user.is_authenticated:
        return redirect('dashboard:home')

    MAX_ATTEMPTS = 3
    LOCKOUT_SECS = 15 * 60

    if request.method == 'POST':

        username = request.POST.get('username', '').strip()
        password = request.POST.get('password', '').strip()

        attempts_key = f'login_attempts_{username.lower()}'
        locked_key = f'login_locked_{username.lower()}'

        try:

            # ---------------------------------
            # Lockout check
            # ---------------------------------

            locked_until = cache.get(locked_key)

            if locked_until:
                remaining = int(locked_until - time.time())

                if remaining > 0:
                    mins = math.ceil(remaining / 60)

                    messages.error(
                        request,
                        f"Too many failed login attempts. "
                        f"Please try again in {mins} minute(s)."
                    )

                    return redirect('accounts:login')

                cache.delete(locked_key)
                cache.delete(attempts_key)

            # ---------------------------------
            # Authenticate username/password
            # ---------------------------------

            logger.warning(
                "LOGIN: attempting authentication"
            )

            user = authenticate(
                request,
                username=username,
                password=password
            )

            logger.warning(
                "LOGIN: authentication completed: %s",
                bool(user)
            )

            # ---------------------------------
            # Invalid credentials
            # ---------------------------------

            if user is None:

                attempts = (
                    cache.get(attempts_key) or 0
                ) + 1

                cache.set(
                    attempts_key,
                    attempts,
                    LOCKOUT_SECS
                )

                if attempts >= MAX_ATTEMPTS:

                    cache.set(
                        locked_key,
                        time.time() + LOCKOUT_SECS,
                        LOCKOUT_SECS
                    )

                    messages.error(
                        request,
                        "Too many failed login attempts. "
                        "Your account has been locked for 15 minutes."
                    )

                else:

                    remaining_attempts = (
                        MAX_ATTEMPTS - attempts
                    )

                    messages.error(
                        request,
                        f"Invalid username or password. "
                        f"You have {remaining_attempts} attempt(s) remaining "
                        f"before a 15-minute lockout."
                    )

                return redirect('accounts:login')

            # ---------------------------------
            # Deleted account check
            # ---------------------------------

            if user.is_deleted:

                messages.error(
                    request,
                    "This account has been deleted and can no longer be used."
                )

                return redirect('accounts:login')

            # ---------------------------------
            # Clear failed login attempts
            # ---------------------------------

            cache.delete(locked_key)
            cache.delete(attempts_key)

            # ---------------------------------
            # Email verification check
            # ---------------------------------

            if not user.email_verified:

                messages.warning(
                    request,
                    "Please verify your email address before logging in. "
                    "Check your inbox for the verification link."
                )

                return redirect('accounts:login')

            # ---------------------------------
            # Account approval check
            # ---------------------------------

            if not user.is_approved:

                messages.warning(
                    request,
                    "Your account is pending admin approval. "
                    "Please wait for the HOA admin to activate your account."
                )

                return redirect('accounts:login')

            # ---------------------------------
            # Active account check
            # ---------------------------------

            if not user.is_active:

                messages.error(
                    request,
                    "Your account has been suspended. "
                    "Please contact the HOA administrator for assistance."
                )

                return redirect('accounts:login')

            # ---------------------------------
            # Email check (primary OTP channel)
            # ---------------------------------

            if not user.email:
                messages.error(
                    request,
                    "No email address is registered on your account. "
                    "Please contact the HOA administrator."
                )
                return redirect('accounts:login')

            # ---------------------------------
            # Remember Me
            # ---------------------------------

            request.session['login_remember_me'] = bool(
                request.POST.get('remember_me')
            )

            # ---------------------------------
            # Email OTP (primary channel)
            # ---------------------------------

            logger.warning(
                "LOGIN: OTP enabled = %s",
                settings.REQUIRE_LOGIN_OTP
            )

            if settings.REQUIRE_LOGIN_OTP:
                otp_sent, otp_error = send_login_email_otp(request, user)

                if not otp_sent:
                    messages.error(
                        request,
                        otp_error or "Unable to send email OTP."
                    )
                    return redirect('accounts:login')

                request.session["login_email_otp_sent_at"] = time.time()
                request.session.modified = True
                return redirect('accounts:verify_otp')

            # ---------------------------------
            # Login when OTP is disabled
            # ---------------------------------

            login(request, user)

            remember_me = request.session.get(
                'login_remember_me',
                False
            )

            if remember_me:
                request.session.set_expiry(2592000)
            else:
                request.session.set_expiry(0)

            request.session.pop(
                'login_remember_me',
                None
            )

            messages.success(
                request,
                f"Welcome back, "
                f"{user.get_full_name() or user.username}!"
            )

            return redirect('dashboard:home')

        except Exception:
            logger.exception(
                "LOGIN ERROR: unexpected error during login"
            )

            messages.error(
                request,
                "Unable to complete login. Please try again."
            )

            return redirect('accounts:login')

    return render(
        request,
        'accounts/login.html'
    )
# --- SECTION: Logout View ---
# Purpose: Log the user out and redirect to the login page.

@login_required
def logout_view(request):
    """
    Logs the current user out.
    Only accepts POST requests to prevent logout via a link (CSRF protection).
    """
    if request.method == 'POST':
        logout(request)
        messages.info(request, "You have been logged out successfully.")
    return redirect('accounts:login')


# --- SECTION: Profile View ---
# Purpose: Show the user's profile and let them edit their own information.


@login_required
def profile_view(request):
    user = request.user
    open_password_modal = False

    if request.method == 'POST':

        # Homeowner adding another property from the Profile page.
        if request.POST.get('form_type') == 'add_property':
            if user.role != UserRole.HOMEOWNER:
                messages.error(request, "Only homeowners can add properties.")
                return redirect('accounts:profile')

            block = request.POST.get('block', '').strip()
            lot = request.POST.get('lot', '').strip()
            street = request.POST.get('street', '').strip()
            address = request.POST.get('address', '').strip()
            lot_size_raw = request.POST.get('lot_size_sqm', '')  # not stripped: spaces are rejected

            if not block or not lot or not lot_size_raw:
                messages.error(request, "Block, Lot, and Lot Area are required.")
                return redirect('accounts:profile')

            try:
                lot_size = clean_lot_area(lot_size_raw, required=True)
            except DjangoValidationError as exc:
                messages.error(request, exc.messages[0])
                return redirect('accounts:profile')

            if Property.objects.filter(
                homeowner=user, block__iexact=block, lot__iexact=lot
            ).exists():
                messages.error(
                    request,
                    "You already have a property registered with this Block and Lot."
                )
                return redirect('accounts:profile')

            Property.objects.create(
                homeowner=user,
                block=block,
                lot=lot,
                street=street,
                address=address,
                lot_size_sqm=lot_size,
                # New homeowner-submitted properties await admin approval.
                is_active=False,
            )
            notify_admins(
                "Property awaiting approval",
                (
                    f"{user.get_full_name() or user.username} submitted "
                    f"Block {block}, Lot {lot} for approval."
                ),
                reverse('accounts:pending_approvals') + '?tab=all&role=HOMEOWNER',
            )
            messages.success(
                request,
                "Property submitted successfully. It will be available for monthly dues after admin approval."
            )
            return redirect('accounts:profile')

        # Change Password form
        if request.POST.get('form_type') == 'change_password':
            password_form = StrongPasswordChangeForm(
                user,
                request.POST
            )
            form = ProfileEditForm(instance=user)

            if password_form.is_valid():
                updated_user = password_form.save()

                update_session_auth_hash(request, updated_user)

                # In-app notification
                notify_user(
                    updated_user,
                    "Password Changed",
                    "Your account password was changed successfully.",
                    reverse('accounts:profile')
                )

                # Email notification through the configured Resend backend
                if updated_user.email:
                    try:
                        send_mail(
                            subject="DNV4 HOA — Password Changed",
                            message=(
                                f"Hello {updated_user.get_full_name() or updated_user.username},\n\n"
                                "Your DNV4 HOA account password was changed successfully.\n\n"
                                "If you made this change, no further action is needed. "
                                "If you did not change your password, please contact "
                                "the HOA administrator immediately.\n\n"
                                "For your security, this email does not contain your password."
                            ),
                            from_email=settings.DEFAULT_FROM_EMAIL,
                            recipient_list=[updated_user.email],
                            fail_silently=True,
                        )
                    except Exception:
                        logger.exception(
                            "Failed to send password-change email."
                        )

                messages.success(
                    request,
                    "Your password has been changed successfully."
                )
                return redirect('accounts:profile')
            open_password_modal = True

        # Edit Profile form
        else:
            form = ProfileEditForm(
                request.POST,
                request.FILES,
                instance=user
            )
            password_form = StrongPasswordChangeForm(user)

            if form.is_valid():
                form.save()
                messages.success(
                    request,
                    "Your profile has been updated successfully."
                )
                return redirect('accounts:profile')

    else:
        form = ProfileEditForm(instance=user)
        password_form = StrongPasswordChangeForm(user)

    homeowner_properties = (
        Property.objects.filter(homeowner=user).order_by('block', 'lot')
        if user.role == UserRole.HOMEOWNER
        else Property.objects.none()
    )

    return render(request, 'accounts/profile.html', {
        'form': form,
        'password_form': password_form,
        'user_profile': user,
        'open_password_modal': open_password_modal,
        'homeowner_properties': homeowner_properties,
    })

# --- SECTION: Change Password (self-service) ---
# Purpose: Let the logged-in user change their own password.

@login_required
def change_password_view(request):
    if request.method == 'POST':
        form = StrongPasswordChangeForm(request.user, request.POST)
        if form.is_valid():
            user = form.save()
            # Keep the user logged in after password change
            update_session_auth_hash(request, user)
            messages.success(request, "Your password has been changed successfully.")
            return redirect('accounts:profile')
        else:
            messages.error(request, "Please correct the errors below.")
    else:
        form = StrongPasswordChangeForm(request.user)

    return render(request, 'accounts/change_password.html', {'form': form})


# --- SECTION: Admin — Reset User Password ---
# Purpose: Admin sets a new password for any user without needing the old one.

@admin_required
def admin_reset_password_view(request, user_id):
    target_user = get_object_or_404(CustomUser, id=user_id, is_approved=True)

    if request.method == 'POST':
        form = StrongSetPasswordForm(target_user, request.POST)
        if form.is_valid():
            form.save()
            name = target_user.get_full_name() or target_user.username
            messages.success(request, f"Password for {name} has been reset successfully.")
            return redirect('accounts:user_detail', user_id=user_id)
        else:
            messages.error(request, "Please correct the errors below.")
    else:
        form = StrongSetPasswordForm(target_user)

    return render(request, 'accounts/admin_reset_password.html', {
        'form': form,
        'target_user': target_user,
    })


# --- SECTION: Admin — Pending Approvals List ---
# Purpose: Show admins a list of users who have registered but not yet been approved.

@admin_required
def pending_approvals_view(request):
    active_tab = request.GET.get('tab', 'pending')
    page_number = request.GET.get('page')
    role_filter = request.GET.get('role', '')
    status_filter = request.GET.get('status', '')

    # =========================================================
    # PENDING APPROVALS
    # Only HOMEOWNER and TENANT can appear here.
    # ADMIN accounts are NOT for approval.
    # =========================================================
    pending_users_qs = CustomUser.objects.filter(
        is_approved=False,
        is_active=False,
        email_verified=True,
        is_deleted=False,
    ).exclude(
        role=UserRole.ADMIN
    ).order_by('date_joined')

    # =========================================================
    # ALL USERS
    # Includes ADMIN, HOMEOWNER, and TENANT.
    # =========================================================
    all_users_qs = CustomUser.objects.filter(
        is_approved=True
    ).order_by(
        'last_name',
        'first_name'
    )

    # Role filter
    if role_filter:
        all_users_qs = all_users_qs.filter(
            role=role_filter
        )

    # Status filter
    if status_filter == 'active':
        all_users_qs = all_users_qs.filter(
            is_deleted=False,
            is_active=True
        )

    elif status_filter == 'suspended':
        all_users_qs = all_users_qs.filter(
            is_deleted=False,
            is_active=False
        )

    elif status_filter == 'deleted':
        all_users_qs = all_users_qs.filter(
            is_deleted=True
        )

    # =========================================================
    # PAGINATION
    # =========================================================
    
    if active_tab == 'all':

        all_paginator = Paginator(
            all_users_qs,
            10
        )

        all_page_obj = all_paginator.get_page(
            page_number
        )

        pending_page_obj = None

    else:

        pending_paginator = Paginator(
            pending_users_qs,
            10
        )

        pending_page_obj = pending_paginator.get_page(
            page_number
        )

        all_page_obj = None

    # =========================================================
    # RENDER
    # =========================================================
    return render(
        request,
        'accounts/pending_approvals.html',
        {
            'pending_users': pending_page_obj,
            'page_obj': pending_page_obj,

            'all_users': all_page_obj,
            'all_page_obj': all_page_obj,

            'active_tab': active_tab,

            'role_filter': role_filter,
            'status_filter': status_filter,

            # Actual pending count.
            # ADMIN is excluded automatically.
            'pending_count': pending_users_qs.count(),

            'role_choices': [
                ('ADMIN', 'Admin'),
                ('HOMEOWNER', 'Homeowner'),
                ('TENANT', 'Tenant'),
            ],
        }
    )
    
# --- SECTION: Admin — Approve User ---
# Purpose: Admin approves a pending user, making their account active.

@admin_required
def approve_user_view(request, user_id):
    """
    Admin approves a specific user account.

    Deleted accounts cannot be approved or reactivated.
    """

    if request.method == 'POST':
        user_to_approve = get_object_or_404(
            CustomUser,
            id=user_id
        )

        # Deleted accounts must remain disabled.
        if user_to_approve.is_deleted:
            messages.error(
                request,
                "This account was deleted and cannot be reactivated."
            )
            return redirect('accounts:pending_approvals')

        # Activate the account
        user_to_approve.is_approved = True
        user_to_approve.is_active = True
        user_to_approve.save(
            update_fields=[
                'is_approved',
                'is_active'
            ]
        )

        notify_user(
            user_to_approve,
            "Account approved",
            "Your HOA Hub account has been approved. You can now log in.",
            reverse('accounts:login'),
        )

        messages.success(
            request,
            f"{user_to_approve.get_full_name() or user_to_approve.username}'s "
            f"account has been approved."
        )

    return redirect('accounts:pending_approvals')

# --- SECTION: Admin — Suspend User ---
# Purpose: Admin suspends an approved user, preventing login without deleting their account.

@admin_required
def suspend_user_view(request, user_id):
    user_to_suspend = get_object_or_404(
        CustomUser,
        id=user_id
    )

    # Admin accounts cannot be suspended
    if user_to_suspend.role == UserRole.ADMIN:
        messages.error(
            request,
            "Admin accounts cannot be suspended."
        )
        return redirect(
            'accounts:pending_approvals'
        )

    # Deleted accounts cannot be suspended
    if user_to_suspend.is_deleted:
        messages.error(
            request,
            "Deleted accounts cannot be suspended."
        )
        return redirect(
            'accounts:pending_approvals'
        )

    # Suspend the account
    user_to_suspend.is_active = False
    user_to_suspend.save(
        update_fields=['is_active']
    )

    messages.success(
        request,
        f"{user_to_suspend.get_full_name()}'s account has been suspended."
    )

    return redirect(
        'accounts:pending_approvals'
    )
    
# --- SECTION: Admin — Unsuspend User ---
# Purpose: Admin reactivates a previously suspended account.

@admin_required
def unsuspend_user_view(request, user_id):
    user_to_unsuspend = get_object_or_404(
        CustomUser,
        id=user_id
    )

    # Admin accounts cannot be unsuspended/activated
    # through the suspend/unsuspend function.
    if user_to_unsuspend.role == UserRole.ADMIN:
        messages.error(
            request,
            "Admin accounts cannot be activated or suspended."
        )
        return redirect('accounts:pending_approvals')

    # Deleted accounts cannot be activated
    if user_to_unsuspend.is_deleted:
        messages.error(
            request,
            "Deleted accounts cannot be activated."
        )
        return redirect(
            'accounts:pending_approvals'
        )

    # Only approved users can be activated
    if not user_to_unsuspend.is_approved:
        messages.error(
            request,
            "This account has not been approved yet."
        )
        return redirect(
            'accounts:pending_approvals'
        )

    # Activate the account
    user_to_unsuspend.is_active = True
    user_to_unsuspend.save(
        update_fields=['is_active']
    )

    messages.success(
        request,
        f"{user_to_unsuspend.get_full_name()}'s account has been activated."
    )

    return redirect(
        'accounts:pending_approvals'
    )
# --- SECTION: Admin — Delete User ---
# Purpose: Allow admins to soft-delete an approved non-admin account.
# Keeps booking and transaction history intact.

@admin_required
def delete_user_view(request, user_id):
    if request.method != 'POST':
        return redirect('accounts:pending_approvals')

    user_to_delete = get_object_or_404(CustomUser, id=user_id)
    username = user_to_delete.get_full_name() or user_to_delete.username

    # Never allow an admin account to be deleted through this action.
    if user_to_delete.role == UserRole.ADMIN:
        messages.error(request, "Admin accounts cannot be deleted here.")
        return redirect('accounts:pending_approvals')

    # Already deleted accounts should not be processed again.
    if user_to_delete.is_deleted:
        messages.info(request, f"{username}'s account is already deleted.")
        return redirect('accounts:pending_approvals')

    # Soft-delete to preserve related booking and transaction history.
    user_to_delete.is_deleted = True
    user_to_delete.deleted_at = timezone.now()
    user_to_delete.is_active = False
    user_to_delete.save(
        update_fields=['is_deleted', 'deleted_at', 'is_active']
    )
    notify_admins(
        "Account deleted",
        f"{username}'s account has been deleted by an administrator.",
        reverse("accounts:pending_approvals") + "?tab=all&status=deleted",
    )

    messages.success(
        request,
        f"{username}'s account has been deleted. Related history has been retained."
    )
    return redirect('accounts:pending_approvals')


# --- SECTION: Admin — User Detail ---
# Purpose: Show admin a read-only profile page for any approved user.


@admin_required
def user_detail_view(request, user_id):
    target_user = get_object_or_404(
        CustomUser,
        id=user_id,
        is_approved=True,
    )

    target_properties = (
        Property.objects.filter(homeowner=target_user).order_by(
            'block', 'lot'
        )
        if target_user.role == UserRole.HOMEOWNER
        else Property.objects.none()
    )

    if request.method == 'POST':
        # Save tenant classification and effective date independently from homeowner settings.
        if target_user.role == UserRole.TENANT and request.POST.get('form_type') == 'tenant_classification':
            classification = request.POST.get('tenant_classification', '').strip()
            effective_date_raw = request.POST.get('tenant_effective_date', '').strip()

            valid_classifications = {
                value for value, _label in CustomUser.TenantClassification.choices
            }

            if classification not in valid_classifications:
                messages.error(request, 'Please select a valid tenant classification.')
            elif not effective_date_raw:
                messages.error(request, 'Please select a tenant effective date.')
            else:
                try:
                    effective_date = date.fromisoformat(effective_date_raw)
                except ValueError:
                    effective_date = None

                if effective_date is None:
                    messages.error(request, 'Please enter a valid effective date.')
                else:
                    target_user.tenant_classification = classification
                    target_user.tenant_effective_date = effective_date
                    with transaction.atomic():
                        target_user.save(update_fields=[
                            'tenant_classification',
                            'tenant_effective_date',
                        ])

                        # Generate the current and next 24 months of tenant
                        # dues using the fixed amount configured in Payment Settings.
                        created_current, _tenant_message = generate_tenant_monthly_dues(
                            member=target_user
                        )
                        created_future = generate_future_tenant_monthly_dues(
                            target_user,
                            months=24,
                        )

                    messages.success(
                        request,
                        'Tenant classification and effective date saved successfully. '
                        f'Generated {created_current + created_future} monthly due(s).'
                    )

            return redirect('accounts:user_detail', user_id=target_user.id)

        # Admin can update the landlord/homeowner details for a tenant.
        if target_user.role == UserRole.TENANT and request.POST.get('form_type') == 'tenant_homeowner':
            linked_homeowner_id = request.POST.get('linked_homeowner', '').strip()
            landlord_name = request.POST.get('landlord_name', '').strip()
            landlord_contact_number = request.POST.get('landlord_contact_number', '').strip()
            landlord_address = request.POST.get('landlord_address', '').strip()

            linked_homeowner = None
            if linked_homeowner_id:
                linked_homeowner = CustomUser.objects.filter(
                    pk=linked_homeowner_id,
                    role=UserRole.HOMEOWNER,
                    is_approved=True,
                    is_active=True,
                    is_deleted=False,
                ).first()

                if linked_homeowner is None:
                    messages.error(
                        request,
                        "Please select a valid active homeowner account."
                    )
                    return redirect('accounts:user_detail', user_id=target_user.id)

                # Use the selected account's details when the corresponding
                # manual field was left blank. The fields remain editable.
                landlord_name = landlord_name or (
                    linked_homeowner.get_full_name() or linked_homeowner.username
                )
                landlord_contact_number = (
                    landlord_contact_number or linked_homeowner.contact_number
                )
                landlord_address = landlord_address or linked_homeowner.address

            with transaction.atomic():
                target_user.linked_homeowner = linked_homeowner
                target_user.landlord_name = landlord_name
                target_user.landlord_contact_number = landlord_contact_number
                target_user.landlord_address = landlord_address
                target_user.save(update_fields=[
                    'linked_homeowner',
                    'landlord_name',
                    'landlord_contact_number',
                    'landlord_address',
                ])

            messages.success(
                request,
                "Landlord / homeowner details updated successfully."
            )
            return redirect('accounts:user_detail', user_id=target_user.id)

        if target_user.role != UserRole.HOMEOWNER:
            messages.error(
                request,
                "These settings are only available for homeowners."
            )
            return redirect(
                'accounts:user_detail',
                user_id=target_user.id
            )

        # Save the effective date for ONE specific property.
        property_id = request.POST.get('property_id')

        if property_id:
            property_obj = get_object_or_404(
                Property,
                pk=property_id,
                homeowner=target_user,
            )

            effective_date_raw = request.POST.get(
                'monthly_dues_effective_date', ''
            ).strip()

            if not effective_date_raw:
                messages.error(
                    request,
                    "Please select a monthly dues effective date."
                )
            else:
                try:
                    effective_date = date.fromisoformat(
                        effective_date_raw
                    )
                except ValueError:
                    effective_date = None

                if effective_date is None:
                    messages.error(
                        request,
                        "Please enter a valid effective date."
                    )
                else:
                    with transaction.atomic():
                        property_obj.monthly_dues_effective_date = effective_date
                        property_obj.save(
                            update_fields=['monthly_dues_effective_date']
                        )

                        # Remove obsolete unpaid monthly dues for this property
                        # only when they have no payment/PayMongo references.
                        removed_dues = reconcile_monthly_dues_for_property(
                            property_obj
                        )

                        # Generate any missing dues according to the new date.
                        generate_monthly_dues()
                        generate_future_monthly_dues_for_member(
                            target_user,
                            months=24,
                        )

                    messages.success(
                        request,
                        f"Effective date saved for Block "
                        f"{property_obj.block}, Lot {property_obj.lot}. "
                        f"Removed {removed_dues} obsolete unpaid monthly due(s) "
                        "without payment records. Paid or transaction-linked "
                        "records were preserved."
                    )

            return redirect(
                'accounts:user_detail',
                user_id=target_user.id
            )

        # Save the homeowner classification separately.
        classification = request.POST.get(
            'homeowner_classification', ''
        ).strip()

        valid_classifications = {
            value
            for value, _label in target_user._meta.get_field(
                'homeowner_classification'
            ).choices
        }

        if classification not in valid_classifications:
            messages.error(
                request,
                "Please select a valid homeowner classification."
            )
        else:
            target_user.homeowner_classification = classification
            target_user.save(
                update_fields=['homeowner_classification']
            )
            messages.success(
                request,
                "Homeowner classification saved successfully."
            )

        return redirect(
            'accounts:user_detail',
            user_id=target_user.id
        )

    return render(
        request,
        'accounts/user_detail.html',
        {
            'target_user': target_user,
            'target_properties': target_properties,
            'homeowner_accounts': CustomUser.objects.filter(
                role=UserRole.HOMEOWNER,
                is_approved=True,
                is_active=True,
                is_deleted=False,
            ).order_by('last_name', 'first_name', 'username'),
        },
    )

@admin_required
def approve_property_view(request, property_id):
    if request.method != 'POST':
        return redirect('accounts:pending_approvals')

    property_obj = get_object_or_404(
        Property.objects.select_related('homeowner'),
        pk=property_id,
    )
    if property_obj.is_active:
        messages.info(request, "This property is already approved.")
    else:
        property_obj.is_active = True
        property_obj.save(update_fields=['is_active'])
        notify_user(
            property_obj.homeowner,
            "Property approved",
            (
                f"Your property Block {property_obj.block}, Lot {property_obj.lot} "
                "has been approved."
            ),
            reverse('accounts:profile'),
        )
        messages.success(
            request,
            f"Block {property_obj.block}, Lot {property_obj.lot} approved successfully.",
        )
    return redirect('accounts:user_detail', user_id=property_obj.homeowner_id)


@admin_required
def reject_property_view(request, property_id):
    if request.method != 'POST':
        return redirect('accounts:pending_approvals')

    property_obj = get_object_or_404(
        Property.objects.select_related('homeowner'),
        pk=property_id,
        is_active=False,
    )
    homeowner_id = property_obj.homeowner_id
    block, lot = property_obj.block, property_obj.lot
    # Only pending (inactive) submissions are eligible for rejection.
    # Approved properties and their linked financial history are not deleted.
    property_obj.delete()
    messages.success(
        request,
        f"Pending property Block {block}, Lot {lot} was rejected.",
    )
    return redirect('accounts:user_detail', user_id=homeowner_id)


# --- SECTION: Admin — Reject User ---
# Purpose: Admin rejects and deletes a pending user's registration.


@admin_required
def reject_user_view(request, user_id):
    """
    Permanently delete a rejected, unapproved registration.
    Account deletion through delete_user_view remains soft-delete.
    """
    if request.method != 'POST':
        return redirect('accounts:pending_approvals')

    user_to_reject = get_object_or_404(
        CustomUser,
        id=user_id,
    )

    username = user_to_reject.get_full_name() or user_to_reject.username

    # Only reject accounts that have not been approved.
    if user_to_reject.is_approved:
        messages.error(
            request,
            "Cannot reject an already approved account."
        )
        return redirect('accounts:pending_approvals')

    try:
        with transaction.atomic():
            # Remove inactive properties created during registration.
            # Property.homeowner uses on_delete=PROTECT.
            Property.objects.filter(
                homeowner=user_to_reject,
                is_active=False,
            ).delete()

            # Permanently delete the rejected account.
            user_to_reject.delete()

        messages.success(
            request,
            f"{username}'s registration has been permanently rejected and deleted."
        )

    except Exception:
        logger.exception(
            "Failed to permanently delete rejected user ID %s",
            user_id,
        )
        messages.error(
            request,
            "Unable to delete this registration. "
            "Please check the server error log."
        )

    return redirect('accounts:pending_approvals')


@admin_required
def admin_properties_view(request):
    try:
        properties = Property.objects.select_related(
            "homeowner"
        ).order_by("block", "lot")

        homeowners = CustomUser.objects.filter(
            role=UserRole.HOMEOWNER,
            is_deleted=False,
        ).order_by("last_name", "first_name", "username")

        return render(
            request,
            "accounts/admin_properties.html",
            {
                "properties": properties,
                "homeowners": homeowners,
            },
        )

    except Exception:
        logger.exception(
            "MANAGE PROPERTIES ERROR: admin_properties_view failed"
        )
        raise

@admin_required
def admin_property_add_view(request):
    if request.method != "POST":
        return redirect("accounts:admin_properties")

    homeowner_id = request.POST.get("homeowner")
    block = request.POST.get("block", "").strip()
    lot = request.POST.get("lot", "").strip()
    street = request.POST.get("street", "").strip()
    address = request.POST.get("address", "").strip()
    lot_size_raw = request.POST.get("lot_size_sqm", "")  # not stripped: spaces are rejected
    effective_date_raw = request.POST.get("monthly_dues_effective_date", "").strip()

    if not homeowner_id or not block or not lot or not lot_size_raw:
        messages.error(
            request,
            "Please complete all required property fields.",
        )
        return redirect("accounts:admin_properties")

    homeowner = get_object_or_404(
        CustomUser,
        pk=homeowner_id,
        role=UserRole.HOMEOWNER,
        is_deleted=False,
    )

    try:
        lot_size = clean_lot_area(lot_size_raw, required=True)
    except DjangoValidationError as exc:
        messages.error(request, exc.messages[0])
        return redirect("accounts:admin_properties")

    effective_date = None
    if effective_date_raw:
        effective_date = date.fromisoformat(effective_date_raw)

    Property.objects.create(
        homeowner=homeowner,
        block=block,
        lot=lot,
        street=street,
        address=address,
        lot_size_sqm=lot_size,
        monthly_dues_effective_date=effective_date,
        is_active=True,
    )

    messages.success(
        request,
        f"Property Block {block}, Lot {lot} added successfully.",
    )
    return redirect("accounts:admin_properties")



@admin_required
def admin_property_transfer_view(request, property_id):
    """Transfer an existing property to another approved homeowner and preserve history."""
    if request.method != "POST":
        return redirect("accounts:admin_properties")

    with transaction.atomic():
        property_obj = get_object_or_404(
            Property.objects.select_for_update().select_related("homeowner"),
            pk=property_id,
        )
        new_homeowner_id = request.POST.get("new_homeowner", "").strip()
        notes = request.POST.get("notes", "").strip()
        new_homeowner = get_object_or_404(
            CustomUser,
            pk=new_homeowner_id,
            role=UserRole.HOMEOWNER,
            is_approved=True,
            is_active=True,
            is_deleted=False,
        )

        previous_homeowner = property_obj.homeowner
        if previous_homeowner.pk == new_homeowner.pk:
            messages.error(request, "This property already belongs to the selected homeowner.")
            return redirect("accounts:admin_properties")

        PropertyTransferRecord.objects.create(
            property=property_obj,
            previous_homeowner=previous_homeowner,
            new_homeowner=new_homeowner,
            transferred_by=request.user,
            notes=notes,
        )

        property_obj.homeowner = new_homeowner
        property_obj.save(update_fields=["homeowner"])

    try:
        notify_user(
            previous_homeowner,
            "Property ownership transferred",
            f"Block {property_obj.block}, Lot {property_obj.lot} is no longer assigned to your account. Contact the HOA admin if this is unexpected.",
            reverse("accounts:profile"),
        )
        notify_user(
            new_homeowner,
            "Property ownership transferred",
            f"Block {property_obj.block}, Lot {property_obj.lot} has been assigned to your account by the HOA admin.",
            reverse("accounts:profile"),
        )
    except Exception:
        logger.exception("Property transfer saved, but a notification could not be sent.")

    messages.success(
        request,
        f"Block {property_obj.block}, Lot {property_obj.lot} transferred to "
        f"{new_homeowner.get_full_name() or new_homeowner.username}.",
    )
    return redirect("accounts:admin_properties")