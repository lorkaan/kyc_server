from rest_framework.serializers import BaseSerializer


class SerializerRegistry:

    _registry = {}

    @classmethod
    def register(cls, name=None):
        def decorator(serializer_class):

            if not issubclass(serializer_class, BaseSerializer):
                raise TypeError(
                    "Expected a DRF Serializer class."
                )

            key = name or (
                f"{serializer_class.__module__}."
                f"{serializer_class.__qualname__}"
            )

            if key in cls._registry:
                raise ValueError(
                    f"Serializer '{key}' is already registered."
                )

            cls._registry[key] = serializer_class

            return serializer_class

        return decorator

    @classmethod
    def get(cls, name):
        try:
            serializer = cls._registry[name]

            print("Registry value:", serializer)
            print("Type:", type(serializer))
            print("Is class:", isinstance(serializer, type))

            return serializer
        except KeyError:
            raise LookupError(
                f"Serializer '{name}' is not registered."
            )

    @classmethod
    def choices(cls):
        return [
            (name, name)
            for name in cls._registry
        ]

    @classmethod
    def unregister(cls, name):
        cls._registry.pop(name, None)

    @classmethod
    def all(cls):
        return cls._registry.copy()