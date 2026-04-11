import argparse
import csv
import time
from pathlib import Path
import torch
import numpy as np
from PIL import Image, ImageDraw, ImageFont
from sam3.model_builder import build_sam3_image_model
from sam3.model.sam3_image_processor import Sam3Processor


def generate_random_colors(num_colors, seed=None):
    """Generate num_colors visually distinct random colors."""
    if seed is not None:
        np.random.seed(seed)
    # Use HSV color space for better visual separation
    hues = np.linspace(0, 360, num_colors, endpoint=False)
    # Use high saturation and medium-high value for vibrant colors
    colors = []
    for hue in hues:
        # Convert HSV to RGB
        hue_normalized = hue / 360.0
        saturation = 0.7 + np.random.random() * 0.3  # Saturation between 0.7-1.0
        value = 0.6 + np.random.random() * 0.4  # Value between 0.6-1.0
        
        # HSV to RGB conversion
        chroma = value * saturation
        intermediate_value = chroma * (1 - abs((hue_normalized * 6) % 2 - 1))
        min_rgb = value - chroma
        
        if hue_normalized < 1/6:
            red, green, blue = chroma, intermediate_value, 0
        elif hue_normalized < 2/6:
            red, green, blue = intermediate_value, chroma, 0
        elif hue_normalized < 3/6:
            red, green, blue = 0, chroma, intermediate_value
        elif hue_normalized < 4/6:
            red, green, blue = 0, intermediate_value, chroma
        elif hue_normalized < 5/6:
            red, green, blue = intermediate_value, 0, chroma
        else:
            red, green, blue = chroma, 0, intermediate_value
        
        colors.append((int((red + min_rgb) * 255), int((green + min_rgb) * 255), int((blue + min_rgb) * 255)))
    
    return colors


def compute_centroids(masks):
    """
    Compute centroids (center of mass) for each segmentation mask.
    
    Args:
        masks: 3D numpy array of shape (num_segmentations, height, width)
    
    Returns:
        List of (x, y) tuples representing centroid coordinates
    """
    centroids = []
    for segmentation_idx in range(masks.shape[0]):
        mask = masks[segmentation_idx]
        mask_binary = (mask > 0.5).astype(bool)
        
        # Find all non-zero pixel coordinates
        y_coords, x_coords = np.where(mask_binary)
        
        if len(y_coords) > 0:
            # Compute centroid as mean of coordinates
            centroid_x = float(np.mean(x_coords))
            centroid_y = float(np.mean(y_coords))
            centroids.append((centroid_x, centroid_y))
        else:
            # If mask is empty, use center of image
            centroids.append((masks.shape[2] / 2.0, masks.shape[1] / 2.0))
    
    return centroids


def draw_centroid_crosses(image, centroids, cross_size=30):
    """
    Draw green crosses at centroid locations with black outline.
    
    Args:
        image: PIL Image
        centroids: List of (x, y) tuples
        cross_size: Size of the cross in pixels (half-length of each arm)
    
    Returns:
        PIL Image with crosses drawn (same mode as input)
    """
    # Store original mode
    original_mode = image.mode
    
    # Convert to RGB or RGBA for drawing (handle all modes)
    if image.mode not in ('RGB', 'RGBA'):
        # Convert palette, grayscale, etc. to RGB
        if image.mode == 'P' or image.mode == 'L':
            image = image.convert('RGB')
        else:
            image = image.convert('RGBA')
    
    # Create a copy to draw on
    result_image = image.copy()
    draw = ImageDraw.Draw(result_image)
    
    # Colors - match the image mode
    if result_image.mode == 'RGBA':
        black_color = (0, 0, 0, 255)  # RGBA format
        green_color = (0, 255, 0, 255)  # RGBA format
    else:
        black_color = (0, 0, 0)  # RGB format
        green_color = (0, 255, 0)  # RGB format
    
    for centroid_x, centroid_y in centroids:
        x = int(round(centroid_x))
        y = int(round(centroid_y))
        
        # Draw black cross first (3 pixel width) as outline
        draw.line([(x - cross_size, y), (x + cross_size, y)], fill=black_color, width=3)
        draw.line([(x, y - cross_size), (x, y + cross_size)], fill=black_color, width=3)
        
        # Draw green cross on top (1 pixel width)
        draw.line([(x - cross_size, y), (x + cross_size, y)], fill=green_color, width=1)
        draw.line([(x, y - cross_size), (x, y + cross_size)], fill=green_color, width=1)
    
    # Convert back to original mode if it was different
    if result_image.mode != original_mode:
        # For palette mode, we can't easily convert back, so keep RGB/RGBA
        if original_mode not in ('P', 'L', '1'):
            try:
                result_image = result_image.convert(original_mode)
            except:
                # If conversion fails, keep current mode
                pass
    
    return result_image


def get_image_files(path):
    """
    Get all image files from a directory or return a single file path.
    
    Args:
        path: Path to a file or directory
    
    Returns:
        List of image file paths
    """
    path_obj = Path(path)
    
    if path_obj.is_file():
        return [path_obj]
    elif path_obj.is_dir():
        # Common image extensions
        image_extensions = {'.jpg', '.jpeg', '.png', '.bmp', '.tiff', '.tif', '.gif', '.webp'}
        image_files = []
        for ext in image_extensions:
            image_files.extend(path_obj.glob(f'*{ext}'))
            image_files.extend(path_obj.glob(f'*{ext.upper()}'))
        # Filter out files that start with a dot
        image_files = [f for f in image_files if not f.name.startswith('.')]
        return sorted(image_files)
    else:
        raise ValueError(f"Path {path} is neither a file nor a directory")


def draw_no_segmentations_text(image):
    """
    Draw "No segmentations" text in red on the top left corner of the image.
    
    Args:
        image: PIL Image
    
    Returns:
        PIL Image with text drawn
    """
    # Create a copy to draw on, converting to color image if needed
    result_image = image.copy()
    if result_image.mode not in ('RGB', 'RGBA'):
        result_image = result_image.convert('RGB')
    draw = ImageDraw.Draw(result_image)
    
    # Calculate font size based on image dimensions (aim for ~5% of image height)
    font_size = max(40, min(result_image.width, result_image.height) // 20)
    
    # Try to load a large bold font
    font = None
    font_paths = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "/usr/share/fonts/truetype/ttf-dejavu/DejaVuSans-Bold.ttf",
        "/System/Library/Fonts/Helvetica.ttc",  # macOS
        "C:/Windows/Fonts/arialbd.ttf",  # Windows
    ]
    
    for font_path in font_paths:
        try:
            font = ImageFont.truetype(font_path, font_size)
            break
        except (OSError, IOError):
            continue
    
    # If no truetype font found, try to create a larger default font
    if font is None:
        try:
            # Try to load default font and scale it
            font = ImageFont.load_default()
        except:
            font = None
    
    # Red color
    red_color = (255, 0, 0)
    
    # Draw text on top left corner
    text = "No segmentations"
    position = (10, 10)  # Top left with small margin
    
    # Draw text with outline (black) for better visibility on light backgrounds
    if font:
        # Draw black outline first
        outline_color = (0, 0, 0)
        for dx in [-2, -1, 0, 1, 2]:
            for dy in [-2, -1, 0, 1, 2]:
                if dx != 0 or dy != 0:
                    draw.text((position[0] + dx, position[1] + dy), text, fill=outline_color, font=font)
        # Draw red text on top
        draw.text(position, text, fill=red_color, font=font)
    else:
        # Fallback: draw text multiple times to make it bold/visible
        # First draw black outline
        outline_color = (0, 0, 0)
        for dx in [-2, -1, 0, 1, 2]:
            for dy in [-2, -1, 0, 1, 2]:
                if dx != 0 or dy != 0:
                    draw.text((position[0] + dx, position[1] + dy), text, fill=outline_color)
        # Then draw red text
        draw.text(position, text, fill=red_color)
    
    return result_image


def process_single_image(processor, image_path, text_prompt, output_path):
    """
    Process a single image and return timing information.
    
    Args:
        processor: Sam3Processor instance
        image_path: Path to the input image
        text_prompt: Text prompt for segmentation
        output_path: Path to save the output image
    
    Returns:
        Tuple of (num_segments, inference_time)
    """
    # Load image
    image = Image.open(image_path)
    
    # Time the inference
    start_time = time.time()
    
    # Process image
    inference_state = processor.set_image(image)
    
    # Prompt the model with text
    output = processor.set_text_prompt(state=inference_state, prompt=text_prompt)
    
    inference_time = time.time() - start_time
    
    # Get the masks
    masks = output["masks"]
    if masks is None or masks.shape[0] == 0:
        num_segments = 0
        # Create a copy of the input image with "No segmentations" text
        result_image = draw_no_segmentations_text(image)
        result_image.save(output_path)
    else:
        num_segments = masks.shape[0]
        
        # Squeeze masks if needed
        masks = masks.squeeze()
        if masks.dim() == 2:
            masks = masks.unsqueeze(0)
        
        # Overlay segmentations on the original image (centroids are always drawn)
        result_image = overlay_segmentations(image, masks, alpha=0.3)
        
        # Save the result
        result_image.save(output_path)
    
    return num_segments, inference_time


def overlay_segmentations(image, masks, alpha=0.3):
    """
    Overlay segmentation masks on the original image.
    
    Args:
        image: PIL Image
        masks: 3D tensor of shape (num_segmentations, height, width)
        alpha: Transparency level (0.0 to 1.0)
    
    Returns:
        PIL Image with overlayed segmentations
    """
    # Convert image to RGBA if needed
    if image.mode != 'RGBA':
        image = image.convert('RGBA')
    
    # Convert masks to numpy if tensor
    if isinstance(masks, torch.Tensor):
        masks_numpy = masks.cpu().numpy()
    else:
        masks_numpy = np.asarray(masks)
    
    # Ensure masks are 3D: (num_segmentations, height, width)
    if masks_numpy.ndim == 2:
        masks_numpy = masks_numpy[np.newaxis, :, :]  # Add dimension: (1, H, W)
    elif masks_numpy.ndim != 3:
        raise ValueError(f"Expected masks to be 2D or 3D, got {masks_numpy.ndim}D")
    
    num_segmentations = masks_numpy.shape[0]
    
    # Generate random colors for each segmentation
    colors = generate_random_colors(num_segmentations)
    
    # Create overlay image as numpy array
    overlay_array = np.zeros((image.height, image.width, 4), dtype=np.uint8)
    
    # Draw each segmentation with its color
    for segmentation_idx in range(num_segmentations):
        mask = masks_numpy[segmentation_idx]
        # Ensure mask is binary (0 or 1)
        mask_binary = (mask > 0.5).astype(bool)
        
        # Set color for this segmentation
        color = colors[segmentation_idx]
        overlay_array[mask_binary] = (*color, int(255 * alpha))
    
    # Convert overlay to PIL Image
    overlay = Image.fromarray(overlay_array, mode='RGBA')
    
    # Composite overlay onto original image
    result = Image.alpha_composite(image, overlay)
    
    # Always draw centroids
    centroids = compute_centroids(masks_numpy)
    result = draw_centroid_crosses(result, centroids)
    
    return result.convert('RGB')


def main():
    parser = argparse.ArgumentParser(description='Run SAM3 segmentation on an image or directory with text prompt')
    parser.add_argument('image_path', type=str, help='Path to the input image or directory')
    parser.add_argument('text_prompt', type=str, help='Text prompt for segmentation')
    parser.add_argument('-o', '--output', type=str, default=None,
                       help='Output file path (for single image) or output directory name (for directory, default: segmentation_output)')
    
    args = parser.parse_args()
    
    # Get image files
    try:
        image_files = get_image_files(args.image_path)
    except ValueError as e:
        print(f"Error: {e}")
        return
    
    if len(image_files) == 0:
        print(f"Error: No image files found in {args.image_path}")
        return
    
    # Determine if processing single image or directory
    is_directory = Path(args.image_path).is_dir()
    
    # Set up output directory
    if is_directory:
        if args.output is None:
            output_dir = Path('segmentation_output')
        else:
            output_dir = Path(args.output)
        output_dir.mkdir(exist_ok=True, parents=True)
        csv_path = output_dir / 'inference_times.csv'
    else:
        # Single image mode
        if args.output is None:
            output_path = Path('segmentation_output.png')
        else:
            output_path = Path(args.output)
        output_dir = output_path.parent
        output_dir.mkdir(exist_ok=True, parents=True)
    
    # Load the model once and keep it in GPU memory
    print("Loading SAM3 model...")
    model = build_sam3_image_model()
    # Ensure model is on GPU if available
    device = torch.device('cuda' if torch.cuda.is_available() else 'cpu')
    if torch.cuda.is_available():
        model = model.to(device)
        print(f"Model loaded on GPU: {device}")
    else:
        print("Model loaded on CPU")
    
    processor = Sam3Processor(model)
    
    # Process images
    if is_directory:
        print(f"Processing {len(image_files)} images from directory...")
        results = []
        
        for idx, image_file in enumerate(image_files, 1):
            print(f"\n[{idx}/{len(image_files)}] Processing {image_file.name}...")
            
            # Output path with same filename
            output_path = output_dir / image_file.name
            
            try:
                num_segments, inference_time = process_single_image(
                    processor, image_file, args.text_prompt, output_path
                )
                
                results.append({
                    'filename': image_file.name,
                    'num_segments': num_segments,
                    'inference_time': inference_time
                })
                
                print(f"  Found {num_segments} segmentations in {inference_time:.3f}s")
                
            except Exception as e:
                print(f"  Error processing {image_file.name}: {e}")
                results.append({
                    'filename': image_file.name,
                    'num_segments': 0,
                    'inference_time': 0.0
                })
        
        # Write CSV file
        print(f"\nWriting inference times to {csv_path}...")
        with open(csv_path, 'w', newline='') as csvfile:
            writer = csv.DictWriter(csvfile, fieldnames=['image filename', 'number of segments', 'inference time'])
            writer.writeheader()
            for result in results:
                writer.writerow({
                    'image filename': result['filename'],
                    'number of segments': result['num_segments'],
                    'inference time': f"{result['inference_time']:.6f}"
                })
        
        total_time = sum(r['inference_time'] for r in results)
        avg_time = total_time / len(results) if results else 0.0
        print(f"\nDone! Processed {len(image_files)} images")
        print(f"Total inference time: {total_time:.3f}s")
        print(f"Average inference time: {avg_time:.3f}s")
        
    else:
        # Single image mode
        print(f"Processing single image: {image_files[0]}...")
        print(f"Running segmentation with prompt: '{args.text_prompt}'...")
        
        num_segments, inference_time = process_single_image(
            processor, image_files[0], args.text_prompt, output_path
        )
        
        if num_segments == 0:
            print("No detections")
        else:
            print(f"Found {num_segments} segmentations")
            print(f"Inference time: {inference_time:.3f}s")
            print(f"Saved result to {output_path}")
        print("Done!")


if __name__ == "__main__":
    main()
