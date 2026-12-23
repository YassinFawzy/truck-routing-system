from django.urls import path

from . import views

urlpatterns = [
    path('health/', views.health, name='health'),
    path('plan/', views.plan, name='plan'),
    path('plan/heatmap/', views.plan_heatmap, name='plan-heatmap'),
]
