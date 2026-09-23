from django.urls import path
from . import views

app_name = 'activity'

urlpatterns = [
    path(
        'my-activity/',
        views.my_activity,
        name='my_activity'
    ),
]