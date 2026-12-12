"""iot_web URL Configuration

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/2.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""

from django.urls import path, include
from . import views
from . import views_integrations

urlpatterns = [
    path('', views.index , name = 'index'),
    path('home/', views.index , name = 'index'),
    path('aujnjmciejidwwwenixasi/', views.manage1 , name = 'manage1'),
    path('process/', views.process, name = 'process'),
    path('manage/', views.manage , name = 'manage'),
    path('cardselect/', views.card , name = 'card'),
    path('cardedit/', views.edit , name = 'cardedit'),
    path('present/', views.present, name = 'present'),
    path('present/delete/', views.present_delete, name='present_delete'),
    path('termin/', views_integrations.termin, name='termin'),
]
