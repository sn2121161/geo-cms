from django.contrib.auth.models import User
from django.db import models


class Device(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE)
    encrypted = models.BinaryField(blank=True)
    last_step = models.BigIntegerField(default=-1)
    generation = models.PositiveIntegerField(default=0)


class Grant(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    category = models.CharField(max_length=20)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "category"], name="unique_scope")]


class Event(models.Model):
    created = models.DateTimeField(auto_now_add=True, db_index=True)
    actor = models.PositiveBigIntegerField(null=True)
    action = models.CharField(max_length=64)


class Attempt(models.Model):
    key = models.CharField(max_length=64, primary_key=True)
    count = models.PositiveIntegerField(default=0)
    until = models.DateTimeField(db_index=True)
