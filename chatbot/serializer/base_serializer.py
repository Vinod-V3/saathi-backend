from rest_framework import serializers
from chatbot.constants.constants import CHAT_SESSION_OWNER_FIELDS, MIP_LATEST_STATUS_ANNOTATION
from chatbot.models import ChatSession
from chatbot.models.profile_models import Profile
from chatbot.models.company_models import Voice, CompanyChat
from chatbot.services.mip.indicator import annotated_mip_tag, mip_tag_of


class VoiceSerializer(serializers.ModelSerializer):
    class Meta:
        model = Voice
        fields = '__all__'


class ChatSessionSerializer(serializers.ModelSerializer):
    phone = serializers.CharField(write_only=True)
    company_slug = serializers.CharField(write_only=True)
    # The chat's MIP tag in the sidebar: GENERATED, IN_PROGRESS, COMPLETED, STORY_GENERATED,
    # or null for no tag (no MIP, or a closed one). Rule: services/mip/indicator.py mip_tag().
    mip_tag = serializers.SerializerMethodField()

    class Meta:
        model = ChatSession
        fields = '__all__'

    def get_mip_tag(self, instance):
        if hasattr(instance, MIP_LATEST_STATUS_ANNOTATION):
            return annotated_mip_tag(instance)
        return mip_tag_of(instance)

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if not instance.title:
            fallback = getattr(instance, 'first_user_message', None)
            if fallback is None:
                fallback = (
                    CompanyChat.objects
                    .filter(session=instance.session)
                    .exclude(sender_id=1)
                    .order_by('created_at')
                    .values_list('message', flat=True)
                    .first()
                )
            data['title'] = fallback
        return data

    def create(self, validated_data):
        phone = validated_data.pop('phone', None)
        company_slug = validated_data.pop('company_slug', None)
        if phone and company_slug:
            try:
                profile = Profile.objects.get(phone=phone, company__slug=company_slug)
            except Profile.DoesNotExist:
                raise serializers.ValidationError("Profile does not exist.")
            validated_data['profile'] = profile
        return super().create(validated_data)

    def update(self, instance, validated_data):
        # Moving a chat to another profile or user would get around the owner check
        # (chatbot/services/session_ownership.py), so those fields are ignored here.
        for field in CHAT_SESSION_OWNER_FIELDS:
            validated_data.pop(field, None)
        return super().update(instance, validated_data)
