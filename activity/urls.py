from django.urls import path

from . import views


urlpatterns = [
    path(
        'my-activity/',
        views.my_activity,
        name='my_activity'
    ),
]