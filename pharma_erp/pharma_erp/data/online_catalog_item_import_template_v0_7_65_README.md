# Online Catalog Item Import Template

This template is for the real catalogue after the Full Test Data Reset.

## Important rules

- `custom_online_category` must be an enabled leaf Online Category.
- `custom_show_online` should be `0` until the real product is reviewed.
- `custom_online_availability_status` accepts:
  - Available
  - Temporarily Unavailable
  - Coming Soon
  - Hidden
- `custom_search_keywords__aliases` is reused for both internal aliases and online search.
- Do not create a duplicate online-keywords field.
- `image` should contain the uploaded product-image URL.
- Items requiring a prescription must use `custom_requires_prescription = 1`.
- Use `Online Catalog Publishing Readiness` before publication.

## Production Item Master readiness

- Verify that every production item uses **Box** as its default Stock UOM.
- Verify that **Pack Size** (`custom_pack_size`) equals the number of sellable units in one Box. Check fractional Box handling in the existing POS workflow. With Pack Size 5, selling one strip deducts 0.2 Box.
- Keep the synthetic Panadol Extra item with Stock UOM **Strip** out of the production Item Master. During test browsing, confirm that it displays as Strip and is excluded when a Box quantity condition is active.
