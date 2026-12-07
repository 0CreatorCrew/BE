from pydantic import BaseModel, ConfigDict, Field


class ProductResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    product_id: int
    product_code: str = Field(description="제품 코드 (예: 13)")
    product_name: str = Field(description="제품명")
    dosage_form: str = Field(description="제형")
    description: str = Field(description="성상")


class ProductListResponse(BaseModel):
    items: list[ProductResponse]
    total: int
    limit: int
    offset: int
