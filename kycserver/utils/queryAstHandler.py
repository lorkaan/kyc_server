import re

from django.db.models import F, Q, Exists, Model, OuterRef, Subquery, Value
from django.contrib.contenttypes.models import ContentType

from encrypt.serializers import EncryptionValueSerializer
from encrypt.models import REPRESENTATION_HANDLERS

from .compute_functions import COMPUTE_OPS
from party.models import Party, PartyRelationship
from utils.dsl_evaluator import DslEvaluator

from .model_utils import getModelFromName

from .dict_utils import dictToStr, isDict
from .type_utils import isFloat, isInteger, isList, isNumber, isString

from company.models import Company
from kyc.models import KYCRecord, KYCStatus, KycAnswer, KycAnswerOption, KycQuestion, RelationshipRole
from person.models import Person
from watchdog.models import Alert, AlertReason, AlertSeverity, AlertStatus, Signal, SignalSeverity, SignalType

from users.models import User

import pghistory
from django.apps import apps
from django.db import models
from copy import deepcopy
from datetime import date, datetime, timedelta
import uuid
import logging

class QueryAstHandler(DslEvaluator):

    precompute_functions = {
        "now": lambda : datetime.now().isoformat(),
        "now_date": lambda: datetime.now().date().isoformat(),
        "tomorrow_date": lambda: (datetime.now().date() + timedelta(days=1)).isoformat()
    }

    eval_statement_key = "query.where"

    model_name_key = "model"

    query_def_key = "query"

    MAX_DEPTH = 4 # To stop queries going too deep

    OPS = {
        "eq": "",
        "neq": "",
        "lt": "__lt",
        "lte": "__lte",
        "gt": "__gt",
        "gte": "__gte",
        "contains": "__icontains",
        "in": "__in",
        "isnull": "__isnull",
        #"non_empty": lambda v: isList(v) and bool(v)
    }

    ENTITY_REGISTRY = { # Unused as of this moment
        User,
        Company,
        Person,
        RelationshipRole,
        KYCStatus,
        KYCRecord,
        KycQuestion,
        KycAnswer,
        KycAnswerOption,
        AlertStatus,
        AlertSeverity,
        AlertReason,
        Alert,
        SignalSeverity,
        SignalType,
        Signal,
        Party,
        PartyRelationship
    }

    @classmethod
    def get_computed_params(cls, param_def: dict):
        precomputed_params = {}
        if isDict(param_def):
            for name, objDef in param_def.items():
                if objDef.get("type", "") != "computed":
                    continue
                else:
                    compute_func = cls.precompute_functions.get(name, None)
                    if callable(compute_func):
                        precomputed_params[name] = compute_func()
                    else:
                        continue
        return precomputed_params
            

    @classmethod
    def clean_params(cls, param_def: dict, params: dict):
        """
            This function will clean the parameters so it can be properly evaluated. 
            E.g. Set any non-required parameters to None if they do not have a value.
        """
        if not isinstance(params, dict):
            return {}
        if not isinstance(param_def, dict):
            raise ValueError(f"Expected a parameter dictionary to handle having parameters:\nParams: \n{dictToStr(params, prefix="\t")}\nInstead got: {type(param_def)} -> {param_def}")
        new_params = cls.get_computed_params(param_def)
        for name, value in params.items():
            if not param_def[name].get("required", False):
                #expected_type = param_def[name].get("type")
                #if expected_type == "datetime" and isinstance(value, str) and len(value) <= 0:
                #    continue
                #elif expected_type == "string" and isinstance(value, str) and len(value) <= 0:
                #    continue
                #elif expected_type == "uuid" and isinstance(value, str) and len(value) <= 0:
                #    continue
                if isinstance(value, str) and len(value) <= 0:
                    continue
                else:
                    new_params[name] = value
            else:
                new_params[name] = value
        return new_params

    @classmethod
    def validate_params(cls, param_def: dict, params: dict):
        """
        Validate parameter values against the definitions and inject defaults.
        Supports:
        - Required vs optional
        - Default values (mutates `params`)
        - Type checking (including ISO datetime strings)
        """
        if not isinstance(param_def, dict):
            return True
        if not isinstance(params, dict):
            params = {}

        # Check for missing required params
        for name, spec in param_def.items():
            if spec.get("required", False) and name not in params:
                raise ValueError(f"Missing required param: {name}")

        # Inject defaults for optional params
        for name, spec in param_def.items():
            if name not in params and "default" in spec:
                params[name] = spec["default"]

        # Check for unknown params
        for name in params:
            if name not in param_def:
                raise ValueError(f"Unknown param: {name}")

        # Type validation
        for name, value in params.items():
            required_flag = param_def[name].get("required", False)
            if required_flag or value != None:
                expected_type = param_def[name].get("type")
                if expected_type == "datetime":
                    if hasattr(value, "isoformat"):
                        continue
                    elif isinstance(value, str):
                        try:
                            datetime.fromisoformat(value.replace("Z", "+00:00"))
                        except ValueError:
                            raise ValueError(f"Param {name} must be ISO datetime string or datetime object")
                    else:
                        raise ValueError(f"Param {name} must be datetime or ISO string")
                elif expected_type == "string":
                    if isString(value, 0):
                        continue
                    else:
                        raise ValueError(f"Param {name} must be a string, instead got {type(value)} --> {value}")
                elif expected_type == "int":
                    if isInteger(value):
                        continue
                    else:
                        raise ValueError(f"Param {name} must be an Integer, instead got {type(value)} --> {value}")
                elif expected_type == "float":
                    if isFloat(value):
                        continue
                    else:
                        raise ValueError(f"Param {name} must be a Float, instead got {type(value)} --> {value}")
                elif expected_type == "number":
                    if isNumber(value):
                        continue
                    else:
                        raise ValueError(f"Param {name} must be a Number, instead got {type(value)} --> {value}")
                elif expected_type == "boolean":
                    if type(value) == bool:
                        continue
                    else:
                        raise ValueError(f"Param {name} must be a Boolean, instead got {type(value)} --> {value}")
                elif expected_type == "uuid":
                    try:
                        # Accept both UUID objects and valid UUID strings
                        if isinstance(value, uuid.UUID):
                            continue
                        elif isinstance(value, str):
                            uuid.UUID(value)  # will raise ValueError if invalid
                        else:
                            raise ValueError
                    except ValueError:
                        raise ValueError(f"Param {name} must be a valid UUID, instead got {type(value)} --> {value}")
            else:
                cls.logger.error(f"Parameter {name} is not required and is being skipped because it has value: {value}")
        return True

    @classmethod
    def _get_history_model(cls, model):
        """
        Return the pghistory Event model for a tracked model.
        """
        for m in apps.get_models():
            if issubclass(m, pghistory.models.Event):
                if getattr(m, "pgh_model", None) is model:
                    return m
        return None

    @classmethod
    def _resolve_lookup_path(cls, root_model, lookup):
        """ This is from the ModelInterface set up in the automation ingestion engine
        Validates and resolves a Django-style lookup path.
        Returns (final_model, django_lookup)
        """
        parts = lookup.split("__")
        current_model = root_model

        for i, part in enumerate(parts):
            try:
                field = current_model._meta.get_field(part)
            except Exception as err:
                cls.logger.error(f"{type(err)} => {err}")
                # Remaining parts are lookup operators (icontains, in, etc)
                return current_model, "__".join(parts[i:])

            if field.is_relation:
                current_model = field.related_model
            else:
                # terminal concrete field
                return current_model, "__".join(parts[i:])

        return current_model, ""
    
    @classmethod
    def _compile_and(cls, root_model, children):
        if not isList(children):
            raise ValueError(f"Expected a list for AND operations, instead got: {type(children)} ==> {children}")
        
        q = Q()
        for child in children:
            if child is None:
                continue  # skip optional filter not provided
            child_q = cls.compile(root_model, child)
            if child_q:
                q &= child_q
        return q

    @classmethod
    def _compile_or(cls, root_model, children):
        if not isList(children):
            raise ValueError(f"Expected a list for OR operations, instead got: {type(children)} ==> {children}")
        
        q = Q()
        has_valid = False
        for child in children:
            if child is None:
                continue
            child_q = cls.compile(root_model, child)
            if child_q:
                q |= child_q
                has_valid = True
        if not has_valid:
            return None  # entire OR block is empty → return None
        return q

    @classmethod
    def _compile_predicate(cls, root_model, spec):
        if spec is None:
            return None  # skip missing optional predicate

        if not isDict(spec, ["field", "op", "value"]):
            raise ValueError(f"Expected a dictionary with the keys field, op, value. instead got: {type(spec)} ==> {spec}")

        field = spec["field"]
        op = spec["op"]
        value = spec.get("value")
        target_model = spec.get("fk_model", None) #handle generic foreign key

        # Separate the fields from each other
        root_field = None
        fields = field.split(":", 1)
        if len(fields) == 2:
            root_field = fields[0]
            field = fields[1]
            

        if op not in cls.OPS:
            raise ValueError(f"Unsupported operator: {op}")
        
        # 🔥 HANDLE isnull FIRST
        if op == "isnull":
            if value is None:
                value = True  # treat null as IS NULL
            elif not isinstance(value, bool):
                raise ValueError("isnull must be boolean or null")


        # 🔥 THEN skip None for other operators
        elif value is None or (isinstance(value, str) and value.strip() == ""):
            return None

        # This seems unused. But it might still be required.
        #final_model, lookup = cls._resolve_lookup_path(root_model, field)

        if field.count("__") > cls.MAX_DEPTH:
            raise ValueError("Lookup path too deep")

        if isString(root_field):
            if root_field.count("__") > cls.MAX_DEPTH:
                raise ValueError("Lookup path for root model field path is too deep")

        django_lookup = field + cls.OPS[op]

        if target_model is not None: # Handle generic foreign key
            if isString(target_model):
                target_model = apps.get_model(target_model)

            if not isinstance(target_model, type) or not issubclass(target_model, Model):
                raise TypeError("target_model must be a Django Model class or model string.")
            final_model = None
            lookup = None
            try:
                content_type = ContentType.objects.get_for_model(target_model)

                target_queryset = target_model._base_manager.all()

                if op == "neq":
                    target_queryset = target_queryset.exclude(
                        **{django_lookup: value}
                    )
                else:
                    target_queryset = target_queryset.filter(
                        **{django_lookup: value}
                    )

                if isString(root_field): # Handle when there is a field pointing to a model that has a Generic Foreign Key
                    final_model, lookup = cls._resolve_lookup_path(root_model, root_field)
                    model_ids = final_model.objects.filter(
                        content_type=content_type,
                        object_id__in=target_queryset.values_list("pk", flat=True)
                    ).values_list("pk", flat=True)

                    return Q(**{f"{root_field}__in": model_ids})
                else: # root_model is the model with the Generic Foreign Key
                    return Q(
                        content_type=content_type,
                        object_id__in=target_queryset.values_list("pk", flat=True)
                    )
            except Exception as e:
                cls.logger.error(f"### Error in field: {e}")
                cls.logger.error(f"### Final Model: {final_model}\n\tRoot Model: {root_model}\n\tRoot Field: {root_field}\n\tLookup: {lookup}")
        else:
            q = Q(**{django_lookup: value})

            if op == "neq":
                q = ~q

            return q

    @classmethod
    def _compile_exists(cls, root_model, spec):
        if not isDict(spec, ["field", "op", "value"]):
            raise ValueError(f"Expected a dictionary with the keys field, op, value. instead got: {type(spec)} ==> {spec}")
        field = spec["field"]
        op = spec["op"]
        value = spec.get("value")

        final_model, lookup = cls._resolve_lookup_path(
            root_model, field
        )

        django_lookup = lookup + cls.OPS[op]

        # correlated subquery
        sub_qs = final_model.objects.filter(
            **{django_lookup: value}
        ).filter(
            **{final_model._meta.pk.name: OuterRef("pk")}
        )

        return Exists(sub_qs)

    @classmethod
    def compile(cls, root_model, node):
        if node is None:
            return None  # skip entirely

        if "and" in node:
            return cls._compile_and(root_model, node["and"])
        if "or" in node:
            return cls._compile_or(root_model, node["or"])
        if "not" in node:
            inner_q = cls.compile(root_model, node["not"])
            return ~inner_q if inner_q else None
        if "exists" in node:
            return cls._compile_exists(root_model, node["exists"])
        if "history" in node:
            return cls._compile_history(root_model, node["history"])
        return cls._compile_predicate(root_model, node)
    
    @classmethod
    def _compile_history(cls, root_model, spec):
        history_model = cls._get_history_model(root_model)
        if history_model == None:
            raise ValueError(f"No History available for {root_model}")
        where_ast = spec.get("where", None)
        if where_ast == None:
            raise ValueError("History clause requires 'where' operator")
        history_q = cls.compile(history_model, where_ast)
        subquery = (
            history_model.objects
            .filter(history_q)
            .filter(pgh_obj_id=OuterRef('pk'))
        )
        return Exists(subquery)
    
    @classmethod
    def evaluate(cls, ast_obj, **kwargs):
        entity_name = kwargs.get("model_name", None)
        if not isString(entity_name):
            raise ValueError(
                f"Expected model to be a non-empty string, instead got: "
                f"{type(entity_name)} ==> {entity_name}"
            )
        else:
            try:
                base_model = getModelFromName(entity_name)
            except Exception:
                raise ValueError(f"Could not find a model for the given name: {entity_name}")
            if not issubclass(base_model, models.Model) or base_model not in cls.ENTITY_REGISTRY:
                raise ValueError(f"Model: {base_model} is not authorized to be queried")
            else:
                # ---- Compile + execute ----
                predicate = cls.compile(base_model, ast_obj)

                if predicate is None:
                    # Explicit decision: no predicate means empty filter (allowed)
                    return base_model.objects.all()

                return base_model.objects.filter(predicate)
    
    @classmethod
    def run(cls, query_def, params={}, **kwargs):
        # ---- Top-level validation ----
        if not isDict(query_def, keys=["query", "model"]):
            raise ValueError(
                f"Expected a Dictionary with keys query, model, but got: "
                f"{type(query_def)} ==> {dictToStr(query_def) if isinstance(query_def, dict) else query_def}"
            )
        else:
            model_name = query_def.get(cls.model_name_key, None)
            query_ast_def = query_def.get(cls.query_def_key, {})
            return super().run(query_ast_def, params, model_name=model_name, **kwargs)

class FieldDefinitionInterface:

        logger = logging.getLogger()

        field_path_key = "path"
        custom_name_key = "name"
        compute = "compute"
        filters_key = "filters"

        def __init__(self, field_path = None, custom_name=None, compute=None, filters=None):
            if isString(field_path):
                self.field_path = field_path
            else:
                self.field_path = None
            if isString(custom_name):
                self.custom_name = custom_name
            else:
                self.custom_name = None
            if isDict(compute, keys=["op"]):
                self.compute = compute
            else:
                self.compute = None
            if isDict(filters):
                self.filters = filters
            else:
                self.filters = None
            

        @classmethod
        def create(cls, **kwargs):
            fp = kwargs.get(cls.field_path_key, None)
            name = kwargs.get(cls.custom_name_key, None)
            compute = kwargs.get(cls.compute, None)
            filters = kwargs.get(cls.filters_key, None)

            try:
                newObj = cls(fp, name, compute, filters)
            except ValueError as e:
                cls.logger.error(f"ValueError Create Error: {e}")
                newObj = None
            except Exception as e:
                cls.logger.error(f"FieldDefinition Create Error: {e}")
                newObj = None
            finally:
                return newObj

        def __str__(self):
            return f"{self.custom_name}"

def resolve_kyc_answer(answer, value_field):

        if answer is None:
            return None

        if answer.value_encrypt_id:
            plaintext = EncryptionValueSerializer(
                answer.value_encrypt
            ).data.get("plaintext")

            encrypted_field = REPRESENTATION_HANDLERS.get(
                answer.value_encrypt.data_type
            )

            if encrypted_field == value_field:
                return plaintext

        return getattr(answer, value_field, None)

class AnnotatedQueryAstHandler(QueryAstHandler):

    logger = logging.getLogger()

    ANSWER_PATTERN = re.compile(
        r"(?P<key>\w+)\[(?P<code>.+?)\](__(?P<extra_key>\w+))?\.(?P<field>.+)"
    )

    ANSWER_PATH_REGISTRY = {
        "answer": {
            "model": KycAnswer,
            "resolver": resolve_kyc_answer,
            "configs": {
                KYCRecord: {
                    "join": {
                        "kyc_record": OuterRef("pk")
                    },
                    "python_lookup": {
                        "lookup": "kyc_record_id",
                        "root_id": "pk",
                    },
                },
                Party: {
                    "join": {
                        "kyc_record__party": OuterRef("pk")
                    },
                    "python_lookup": {
                        "lookup": "kyc_record__party_id",
                        "root_id": "pk",
                    },
                },
            },
        },

        "party_answer": {
            "model": KycAnswer,
            "resolver": resolve_kyc_answer,
            "configs": {
                PartyRelationship: {
                    "join": {
                        "kyc_record__party": OuterRef("party_id")
                    },
                    "filters": {
                        "kyc_record__is_current": True,
                        "repeat_index": 0,
                    },
                    "python_lookup": {
                        "lookup": "kyc_record__party_id",
                        "root_id": "party_id",
                    },
                },
            },
        },

        "target_party_answer": {
            "model": KycAnswer,
            "resolver": resolve_kyc_answer,
            "configs": {
                PartyRelationship: {
                    "join": {
                        "kyc_record__party": OuterRef("target_party_id")
                    },
                    "filters": {
                        "kyc_record__is_current": True,
                        "repeat_index": 0,
                    },
                    "python_lookup": {
                        "lookup": "kyc_record__party_id",
                        "root_id": "target_party_id",
                    },
                },
            },
        },
    }

    path_splitter = "."
    field_def_key = f"query{path_splitter}fields"
    annotate_flag_key = "annotateFlag"

    # ---------------------------------------------------------
    # FIELD SPLITTING
    # ---------------------------------------------------------

    @classmethod
    def split_fields(cls, field_defs):
        """
        Separates field definitions into:
        - db_fields: ORM paths, answer-path subqueries, computed fields
        - virtual_fields: Python-resolved dot paths
        """

        db_fields = []
        virtual_fields = []

        if not isList(field_defs):
            return db_fields, virtual_fields

        for fd in field_defs:
            if not fd:
                continue

            path = getattr(fd, "field_path", None)
            compute = getattr(fd, "compute", None)

            is_computed = isDict(compute, keys=["op"])

            if is_computed:
                db_fields.append(fd)
                continue

            if not isString(path) or not path.strip():
                continue

            if cls.ANSWER_PATTERN.fullmatch(path):
                db_fields.append(fd)

            elif "." in path:
                virtual_fields.append(fd)

            else:
                db_fields.append(fd)

        return db_fields, virtual_fields

    # ---------------------------------------------------------
    # DOT PATH RESOLUTION
    # ---------------------------------------------------------

    @classmethod
    def resolve_dot_path(cls, obj, path):
        """
        Resolve dot-notation paths dynamically.

        Supports:
        - party.target.name
        - party.name
        - target.name

        Special keyword:
        - target -> GenericForeignKey (content_object)
        """

        if not obj or not isString(path):
            return None

        parts = path.split(".")
        cur = obj

        for part in parts:

            if cur is None:
                return None

            if part == "target":
                cur = getattr(cur, "content_object", None)

            else:
                cur = getattr(cur, part, None)

        return cur

    @classmethod
    def get_attr_path(cls, obj, path):
        """
        Resolve Django-style __ attribute paths in Python.
        """

        current = obj

        for part in path.split("__"):

            if current is None:
                return None

            current = getattr(current, part, None)

        return current

    # ---------------------------------------------------------
    # VALUE NORMALIZATION
    # ---------------------------------------------------------

    @classmethod
    def normalize_value(cls, value):

        if isinstance(value, Model):
            return str(value)

        if isinstance(value, uuid.UUID):
            return str(value)

        if isinstance(value, (datetime, date)):
            return value.isoformat()

        return value

    # ---------------------------------------------------------
    # VIRTUAL FIELDS
    # ---------------------------------------------------------

    @classmethod
    def apply_virtual_fields(cls, data, objects, virtual_fields):

        if not isList(data) or not isList(virtual_fields):
            return data

        for row, obj in zip(data, objects):

            if not isinstance(row, dict):
                continue

            for fd in virtual_fields:

                path = fd.field_path
                key = fd.custom_name or path.replace(".", "_")

                row[key] = cls.normalize_value(
                    cls.resolve_dot_path(obj, path)
                )

        return data

    # ---------------------------------------------------------
    # ENCRYPTED ANSWER ENRICHMENT
    # ---------------------------------------------------------

    @classmethod
    def apply_encrypted_answer_fields(
        cls,
        data,
        objects,
        field_defs,
        root_model,
    ):
        """
        Enrich SQL annotation dictionaries with decrypted KYC answers.

        SQL remains responsible for normal answer values.

        Python only replaces the SQL result when the selected
        KycAnswer has value_encrypt_id populated.
        """

        if not data or not objects or not field_defs:
            return data

        for fd in field_defs:

            path = getattr(fd, "field_path", None)

            if not isinstance(path, str):
                continue

            match = cls.ANSWER_PATTERN.fullmatch(path)

            if not match:
                continue

            key = match.group("key")
            question_code = match.group("code")
            extra_key = match.group("extra_key")
            value_field = match.group("field")

            # Only direct KycAnswer value fields are handled here.
            if extra_key:
                continue

            config = cls.ANSWER_PATH_REGISTRY.get(key)

            if not config:
                continue

            config_data = config["configs"].get(root_model)

            if not config_data:
                continue

            python_lookup = config_data.get("python_lookup")

            if not python_lookup:
                continue

            answer_model = config["model"]
            resolver = config.get("resolver")

            if not resolver:
                continue

            lookup_field = python_lookup["lookup"]
            root_id_field = python_lookup["root_id"]

            root_ids = {
                cls.get_attr_path(obj, root_id_field)
                for obj in objects
            }

            root_ids.discard(None)

            if not root_ids:
                continue

            answer_filters = {
                f"{lookup_field}__in": root_ids,
                "question__key": question_code,
                **config_data.get("filters", {}),
                **(fd.filters or {}),
            }

            answers = (
                answer_model.objects
                .filter(**answer_filters)
                .select_related(
                    "value_encrypt",
                    "value_encrypt__encrypt_type",
                )
                .order_by("pk")
            )

            answer_by_root = {}

            for answer in answers:

                answer_root_id = cls.get_attr_path(
                    answer,
                    lookup_field,
                )

                if answer_root_id not in answer_by_root:
                    answer_by_root[answer_root_id] = answer

            output_key = (
                fd.custom_name
                or path.replace("__", "_")
            )

            for row, obj in zip(data, objects):

                if not isinstance(row, dict):
                    continue

                root_id = cls.get_attr_path(
                    obj,
                    root_id_field,
                )

                answer = answer_by_root.get(root_id)

                if answer is None:
                    continue

                # Only decrypt when the FK exists.
                if not answer.value_encrypt_id:
                    continue

                encrypted_field = REPRESENTATION_HANDLERS.get(
                    answer.value_encrypt.data_type
                )

                # Ensure the encrypted value belongs to this field.
                if encrypted_field != value_field:
                    continue

                row[output_key] = cls.normalize_value(
                    resolver(answer, value_field)
                )

        return data

    # ---------------------------------------------------------
    # QUERY DEFINITION HELPERS
    # ---------------------------------------------------------

    @classmethod
    def find_value_from_path(cls, obj, path):

        if not isString(path):
            return None

        path_elems = path.split(cls.path_splitter)
        cur = obj

        for p in path_elems:

            if isDict(cur):
                cur = cur.get(p, None)

            else:
                return None

        return cur

    @classmethod
    def getFields(cls, fields_defs):

        if not isList(fields_defs):
            return None

        fields = []

        for field_def in fields_defs:

            if isDict(field_def):

                cur_def = FieldDefinitionInterface.create(
                    **field_def
                )

                if cur_def is not None:
                    fields.append(cur_def)

        return fields

    # ---------------------------------------------------------
    # SQL ANSWER SUBQUERIES
    # ---------------------------------------------------------

    @classmethod
    def do_subquery_path(cls, root_model, match):

        key = match.group("key")
        question_code = match.group("code")
        value_field = match.group("field")
        extra_key = match.group("extra_key")

        config = cls.ANSWER_PATH_REGISTRY.get(key)

        if not isDict(config, keys=["model", "configs"]):
            raise ValueError(f"No config object for {key}")

        config_model = config.get("model")
        config_configs = config.get("configs")

        if not config_model or not config_configs:
            raise ValueError(f"Invalid config for {key}")

        config_data = config_configs.get(root_model)

        if not config_data:
            raise ValueError(
                f"No answer path configured for {root_model}"
            )

        filters = {
            **config_data["join"],
            **config_data.get("filters", {}),
            "question__key": question_code,
        }

        subquery = (
            config_model.objects
            .filter(**filters)
            .order_by("pk")
            .values(
                f"{extra_key.lstrip('_')}__{value_field}"
                if extra_key else value_field
            )[:1]
        )

        return subquery

    # ---------------------------------------------------------
    # EXPRESSION RESOLUTION
    # ---------------------------------------------------------

    @classmethod
    def resolve_expression(
        cls,
        value,
        root_model,
        filters=None,
    ):

        if isDict(value, keys=["op"]):
            return cls.build_computed(value, root_model)

        if isinstance(value, str):

            match = cls.ANSWER_PATTERN.fullmatch(value)

            if match:

                queryset = cls.do_subquery_path(
                    root_model,
                    match,
                )

                if filters:
                    queryset = queryset.filter(**filters)

                return Subquery(queryset)

            if not filters:
                return F(value.replace(".", "__"))

            queryset = (
                root_model.objects
                .filter(
                    pk=OuterRef("pk"),
                    **filters,
                )
                .order_by()
                .values(value.replace(".", "__"))[:1]
            )

            return Subquery(queryset)

        return Value(value)

    # ---------------------------------------------------------
    # COMPUTED FIELDS
    # ---------------------------------------------------------

    @classmethod
    def build_computed(cls, fd, root_model):

        compute_def = (
            fd.compute
            if hasattr(fd, "compute")
            else fd
        )

        op = compute_def.get("op")

        if not op:
            raise ValueError("Missing compute operation")

        func = COMPUTE_OPS.get(op)

        if not func:
            raise ValueError(
                f"Unsupported compute op: {op}"
            )

        return func(
            compute_def,
            cls,
            root_model,
        )

    # ---------------------------------------------------------
    # SQL ANNOTATIONS
    # ---------------------------------------------------------

    @classmethod
    def build_annotations(cls, root_model, field_defs):

        annotations = {}

        for fd in field_defs:

            key = (
                fd.custom_name
                or fd.field_path.replace("__", "_")
            )

            compute_def = fd.compute
            path = fd.field_path
            filters = fd.filters

            if compute_def:
                annotations[key] = cls.build_computed(
                    fd,
                    root_model,
                )
                continue

            annotations[key] = cls.resolve_expression(
                path,
                root_model,
                filters,
            )

        return annotations

    # ---------------------------------------------------------
    # SELECT RELATED
    # ---------------------------------------------------------

    @classmethod
    def get_select_related_fields(cls, field_defs):

        related = set()

        for fd in field_defs:

            path = getattr(fd, "field_path", None)
            compute = getattr(fd, "compute", None)

            if isDict(compute, keys=["op"]):
                continue

            if not isinstance(path, str) or not path.strip():
                continue

            if cls.ANSWER_PATTERN.fullmatch(path):
                continue

            parts = path.split("__")[:-1]

            if parts:
                related.add("__".join(parts))

        return list(related)

    # ---------------------------------------------------------
    # MAIN QUERY RUNNER
    # ---------------------------------------------------------

    @classmethod
    def run(cls, query_def, params={}, **kwargs):

        serializer_to_use = kwargs.pop(
            "extra_serializer",
            None,
        ) # not used

        annotateFlag = kwargs.pop(
            cls.annotate_flag_key,
            False,
        )

        results = super().run(
            query_def,
            params,
            **kwargs,
        )

        if not annotateFlag:
            return results

        field_list = cls.getFields(
            cls.find_value_from_path(
                query_def,
                cls.field_def_key,
            )
        )

        if not isList(field_list):
            return results

        db_fields, virtual_fields = cls.split_fields(
            field_list
        )

        select_related_fields = cls.get_select_related_fields(
            db_fields
        )

        if select_related_fields:
            results = results.select_related(
                *select_related_fields
            )

        annotations = cls.build_annotations(
            results.model,
            db_fields,
        )

        if annotations:
            results = results.annotate(**annotations)

        results._virtual_fields = virtual_fields
        results._field_list = field_list

        # Keep the queryset lazy. The caller should perform
        # serialization and Python enrichment after evaluation.
        return results

    # ---------------------------------------------------------
    # FINAL DICTIONARY ENRICHMENT
    # ---------------------------------------------------------

    @classmethod
    def enrich_serialized_data(
        cls,
        results,
        data,
        field_list=None,
        objects=None,
    ):
        """
        Enrich dynamic query dictionaries with virtual fields
        and decrypted KYC answer values.

        The queryset's values() output remains the base data.
        """

        # We need the original queryset for its model and metadata.
        root_model = results.model

        if objects is None:
            objects = list(results)

        if field_list is None:
            field_list = getattr(
                results,
                "_field_list",
                [],
            )

        virtual_fields = getattr(
            results,
            "_virtual_fields",
            [],
        )

        if not isinstance(data, list):
            data = list(data)

        data = [dict(row) for row in data]

        # 1. Add virtual fields.
        data = cls.apply_virtual_fields(
            data,
            objects,
            virtual_fields,
        )

        # 2. Replace encrypted answer values.
        data = cls.apply_encrypted_answer_fields(
            data=data,
            objects=objects,
            field_defs=field_list,
            root_model=root_model,
        )

        return data
