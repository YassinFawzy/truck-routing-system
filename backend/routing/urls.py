"""API routes. Every handler lives in views.py — see its module docstring
for the endpoint contract (stages, status codes, validation rules)."""

from django.urls import path

from . import views

urlpatterns = [
    path('health/', views.health, name='health'),
    path('plan/routes/', views.plan_routes, name='plan-routes'),
    path('plan/assess/', views.plan_assess, name='plan-assess'),
    path('plan/', views.plan, name='plan'),  # compat orchestrator
    path('plan/heatmap/', views.plan_heatmap, name='plan-heatmap'),
]
